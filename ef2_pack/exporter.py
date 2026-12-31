"""Extract Ef2Entry items from Ghost Downloader Task objects for .ef2 / ef2:// export."""
from __future__ import annotations

import base64
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse, urlunparse

from .parser import (
    CRLF,
    Ef2Entry,
    encodeEf2Bytes,
    encodeEf2Uri,
    isSupportedUrl,
    serializeEf2Entries,
    urlScheme,
)

# Default Ghost Downloader BASE_HEADERS noise that IDM does not need in exported .ef2 files.
DEFAULT_NOISE_HEADERS = frozenset({
    "accept-encoding",
    "accept-language",
    "sec-fetch-dest",
    "sec-fetch-mode",
    "sec-fetch-site",
    "sec-fetch-user",
    "upgrade-insecure-requests",
    "range",
    "host",
    "connection",
})
DEFAULT_DUMMY_COOKIE = "down_ip=1"


def _decodeBasicAuth(authValue: str) -> tuple[str, str] | None:
    scheme, sep, token = authValue.strip().partition(" ")
    if not sep or scheme.lower() != "basic":
        return None
    try:
        raw = base64.b64decode(token.strip()).decode("utf-8")
    except Exception:
        return None
    if ":" not in raw:
        return None
    username, password = raw.split(":", 1)
    return username, password


def _buildEntryFromHttpFields(
    *,
    url: str,
    headers: dict[str, str] | None = None,
    userAgent: str = "",
    filename: str = "",
    outputFolder: str = "",
    username: str = "",
    password: str = "",
    postdata: str = "",
    description: str = "",
    includeDefaultCookie: bool = False,
) -> Ef2Entry | None:
    cleanUrl = (url or "").strip()
    if not isSupportedUrl(cleanUrl):
        return None

    cookie = ""
    referer = ""
    headerUa = ""
    extraHeaders: dict[str, str] = {}
    authUser = username
    authPass = password

    for rawName, rawValue in (headers or {}).items():
        if not isinstance(rawName, str) or not isinstance(rawValue, str):
            continue
        name = rawName.strip()
        value = rawValue.strip()
        if not name or not value:
            continue
        lower = name.lower()
        if lower == "cookie":
            if includeDefaultCookie or value != DEFAULT_DUMMY_COOKIE:
                cookie = value
        elif lower in {"referer", "referrer"}:
            referer = value
        elif lower == "user-agent":
            headerUa = value
        elif lower == "authorization":
            decoded = _decodeBasicAuth(value)
            if decoded is not None and not authUser:
                authUser, authPass = decoded
            else:
                extraHeaders[name] = value
        elif lower not in DEFAULT_NOISE_HEADERS:
            extraHeaders[name] = value

    # Extract embedded user:pass from URL if no explicit credentials were provided
    parsed = urlparse(cleanUrl)
    if parsed.username is not None and not authUser:
        authUser = unquote(parsed.username)
        authPass = unquote(parsed.password or "")
        if parsed.hostname:
            host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
            netloc = host + (f":{parsed.port}" if parsed.port else "")
            cleanUrl = urlunparse(parsed._replace(netloc=netloc))

    return Ef2Entry(
        url=cleanUrl,
        cookie=cookie,
        referer=referer,
        userAgent=(userAgent or "").strip() or headerUa,
        username=authUser,
        password=authPass,
        postdata=postdata,
        description=description,
        filename=filename,
        outputFolder=outputFolder,
        extraHeaders=extraHeaders,
    )


def _extractFtpTask(task: Any, *, onlySelected: bool) -> list[Ef2Entry]:
    conn = getattr(task, "connectionInfo", None)
    if conn is None or not getattr(conn, "host", ""):
        return []

    scheme = (getattr(conn, "scheme", "ftp") or "ftp").lower()
    host = conn.host
    if ":" in host:
        host = f"[{host}]"
    port = getattr(conn, "port", 21)
    hasPort = getattr(conn, "hasPort", False)
    netloc = f"{host}:{port}" if hasPort and port else host

    rawUser = getattr(conn, "username", "") or ""
    rawPass = getattr(conn, "password", "") or ""
    isAnonymous = rawUser == "anonymous" and rawPass in {"", "anon@"}
    username = "" if isAnonymous else rawUser
    password = "" if isAnonymous else rawPass
    outputFolder = str(getattr(task, "outputFolder", "") or "")

    files = getattr(task, "files", None) or []
    entries: list[Ef2Entry] = []
    for file in files:
        if onlySelected and not getattr(file, "selected", True):
            continue
        remotePath = getattr(file, "remotePath", "") or ""
        if not remotePath:
            continue
        encodedPath = quote(remotePath if remotePath.startswith("/") else f"/{remotePath}", safe="/")
        url = f"{scheme}://{netloc}{encodedPath}"
        entries.append(
            Ef2Entry(
                url=url,
                username=username,
                password=password,
                filename=getattr(file, "relativePath", "") or Path(remotePath).name,
                outputFolder=outputFolder,
            )
        )
    return entries


def extractEntriesFromTask(
    task: Any,
    *,
    onlySelected: bool = True,
    includeDefaultCookie: bool = False,
) -> list[Ef2Entry]:
    """Extract zero or more Ef2Entry objects from a Ghost Downloader Task."""
    packId = getattr(task, "packId", "")
    outputFolder = str(getattr(task, "outputFolder", "") or "")
    taskName = str(getattr(task, "name", "") or "")
    files = getattr(task, "files", None) or []
    steps = getattr(task, "steps", None) or []

    # 1. FTP tasks carry structured connectionInfo + per-file remotePath
    if packId == "ftp" and hasattr(task, "connectionInfo"):
        entries = _extractFtpTask(task, onlySelected=onlySelected)
        if entries:
            return entries

    # 2. Multi-file tasks whose TaskFile records carry a direct URL (Ef2BatchTask, HuggingFaceTask, etc.)
    stepByFileIndex = {
        getattr(step, "fileIndex", None): step
        for step in steps
        if getattr(step, "fileIndex", None) is not None and isSupportedUrl(str(getattr(step, "url", "") or ""))
    }
    if files:
        fileEntries: list[Ef2Entry] = []
        for file in files:
            if onlySelected and not getattr(file, "selected", True):
                continue
            step = stepByFileIndex.get(getattr(file, "index", None))
            fileUrl = (
                getattr(file, "url", "")
                or getattr(file, "downloadUrl", "")
                or (getattr(step, "url", "") if step is not None else "")
            )
            if not isSupportedUrl(str(fileUrl or "")):
                continue

            headers = dict(getattr(file, "headers", None) or {})
            if step is not None and getattr(step, "headers", None):
                # Step headers reflect any live edits applied after creation
                headers = {**headers, **dict(step.headers)}

            userAgent = (
                (getattr(step, "userAgent", "") if step is not None else "")
                or getattr(file, "userAgent", "")
            )
            entry = _buildEntryFromHttpFields(
                url=str(fileUrl),
                headers=headers,
                userAgent=str(userAgent or ""),
                filename=str(getattr(file, "relativePath", "") or ""),
                outputFolder=outputFolder,
                username=str(getattr(file, "username", "") or ""),
                password=str(getattr(file, "password", "") or ""),
                postdata=str(getattr(file, "postdata", "") or ""),
                description=str(getattr(file, "description", "") or ""),
                includeDefaultCookie=includeDefaultCookie,
            )
            if entry is not None:
                fileEntries.append(entry)
        if fileEntries:
            return fileEntries

    # 3. Step-based HTTP/FTP tasks (HttpTask, GitHub, Zip, Arxiv, Bilibili streams, etc.)
    httpSteps = [
        step
        for step in steps
        if isSupportedUrl(str(getattr(step, "url", "") or ""))
    ]
    if httpSteps:
        seenUrls: set[str] = set()
        stepEntries: list[Ef2Entry] = []
        for idx, step in enumerate(httpSteps):
            stepUrl = str(getattr(step, "url", "")).strip()
            if stepUrl in seenUrls:
                continue
            seenUrls.add(stepUrl)
            stepOutput = str(getattr(step, "outputPath", "") or "")
            filename = Path(stepOutput).name if stepOutput else (taskName if len(httpSteps) == 1 else "")
            entry = _buildEntryFromHttpFields(
                url=stepUrl,
                headers=dict(getattr(step, "headers", None) or {}),
                userAgent=str(getattr(step, "userAgent", "") or ""),
                filename=filename,
                outputFolder=outputFolder,
                includeDefaultCookie=includeDefaultCookie,
            )
            if entry is not None:
                stepEntries.append(entry)
        if stepEntries:
            return stepEntries

    # 4. Fallback to top-level task.url if it is HTTP/HTTPS/FTP
    taskUrl = str(getattr(task, "url", "") or "").strip()
    if isSupportedUrl(taskUrl):
        entry = _buildEntryFromHttpFields(
            url=taskUrl,
            filename=taskName,
            outputFolder=outputFolder,
            includeDefaultCookie=includeDefaultCookie,
        )
        if entry is not None:
            return [entry]

    return []


def isTaskExportable(task: Any, *, onlySelected: bool = True) -> bool:
    """Return True if at least one EF2 entry can be extracted from this task."""
    return bool(extractEntriesFromTask(task, onlySelected=onlySelected))


def exportTasksToEf2Text(
    tasks: Iterable[Any],
    *,
    onlySelected: bool = True,
    includeExtraHeaders: bool = True,
    includeFilename: bool = False,
    includeOutputFolder: bool = False,
    includeDefaultCookie: bool = False,
    lineEnding: str = CRLF,
) -> tuple[str, int, int]:
    """Export tasks to .ef2 text; returns (text, exported_entry_count, skipped_task_count)."""
    entries: list[Ef2Entry] = []
    skipped = 0
    for task in tasks:
        extracted = extractEntriesFromTask(
            task,
            onlySelected=onlySelected,
            includeDefaultCookie=includeDefaultCookie,
        )
        if extracted:
            entries.extend(extracted)
        else:
            skipped += 1

    text = serializeEf2Entries(
        entries,
        includeExtraHeaders=includeExtraHeaders,
        includeFilename=includeFilename,
        includeOutputFolder=includeOutputFolder,
        lineEnding=lineEnding,
    )
    return text, len(entries), skipped


def exportTasksToEf2File(
    tasks: Iterable[Any],
    targetPath: Path | str,
    *,
    encoding: str = "utf-8",
    onlySelected: bool = True,
    includeExtraHeaders: bool = True,
    includeFilename: bool = False,
    includeOutputFolder: bool = False,
    includeDefaultCookie: bool = False,
) -> tuple[int, int]:
    """Write selected tasks to an .ef2 file; returns (exported_entry_count, skipped_task_count)."""
    entries: list[Ef2Entry] = []
    skipped = 0
    for task in tasks:
        extracted = extractEntriesFromTask(
            task,
            onlySelected=onlySelected,
            includeDefaultCookie=includeDefaultCookie,
        )
        if extracted:
            entries.extend(extracted)
        else:
            skipped += 1

    payload = encodeEf2Bytes(
        entries,
        encoding=encoding,
        includeExtraHeaders=includeExtraHeaders,
        includeFilename=includeFilename,
        includeOutputFolder=includeOutputFolder,
    )
    path = Path(targetPath)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return len(entries), skipped


def exportTasksToEf2Uris(
    tasks: Iterable[Any],
    *,
    onlySelected: bool = True,
    includeExtraHeaders: bool = True,
    includeFilename: bool = True,
    includeOutputFolder: bool = False,
    includeDefaultCookie: bool = False,
) -> tuple[list[str], int]:
    """Export tasks to ef2:// URIs; returns (uri_list, skipped_task_count)."""
    uris: list[str] = []
    skipped = 0
    for task in tasks:
        extracted = extractEntriesFromTask(
            task,
            onlySelected=onlySelected,
            includeDefaultCookie=includeDefaultCookie,
        )
        if not extracted:
            skipped += 1
            continue
        for entry in extracted:
            uris.append(
                encodeEf2Uri(
                    entry,
                    includeExtraHeaders=includeExtraHeaders,
                    includeFilename=includeFilename,
                    includeOutputFolder=includeOutputFolder,
                )
            )
    return uris, skipped
