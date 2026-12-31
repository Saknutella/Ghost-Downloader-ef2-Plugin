"""Pure-Python parser and serializer for IDM .ef2 batch files and ef2:// URIs."""
from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urlparse, urlunparse

SUPPORTED_URL_SCHEMES = frozenset({"http", "https", "ftp", "ftps"})
HTTP_SCHEMES = frozenset({"http", "https"})
FTP_SCHEMES = frozenset({"ftp", "ftps"})
CRLF = "\r\n"

_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]+):")
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")

# Boolean switches in MotooriKashin/ef2 CLI syntax that take no value argument.
_EF2_URI_BOOL_FLAGS = frozenset({"-f", "-q", "-n", "--quiet", "--force"})

# Value flags in MotooriKashin/ef2 CLI syntax.
_EF2_URI_VALUE_FLAGS: dict[str, str] = {
    "-u": "url",
    "--url": "url",
    "-r": "referer",
    "--referer": "referer",
    "--referrer": "referer",
    "-a": "userAgent",
    "--user-agent": "userAgent",
    "--ua": "userAgent",
    "-c": "cookie",
    "--cookie": "cookie",
    "-o": "outputFolder",
    "--output": "outputFolder",
    "--dir": "outputFolder",
    "-s": "filename",
    "--filename": "filename",
    "--save": "filename",
    "-d": "postdata",
    "--postdata": "postdata",
    "--data": "postdata",
    "-U": "username",
    "--username": "username",
    "-P": "password",
    "--password": "password",
    "-H": "header",
    "--header": "header",
    "--description": "description",
}


def urlScheme(url: str) -> str:
    match = _SCHEME_RE.match(url.strip())
    return match[1].lower() if match else ""


def isSupportedUrl(url: str) -> bool:
    return urlScheme(url) in SUPPORTED_URL_SCHEMES


def _sanitizeLineValue(value: str) -> str:
    """Prevent embedded newlines from corrupting .ef2 block boundaries."""
    return " ".join(value.replace("\r\n", "\n").replace("\r", "\n").splitlines()).strip()


def _stripMatchingQuotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in {'"', "'"}:
        return token[1:-1]
    return token


def _setCaseInsensitiveHeader(headers: dict[str, str], name: str, value: str) -> None:
    target = name.lower()
    for existing in list(headers):
        if existing.lower() == target:
            del headers[existing]
    headers[name] = value


def _hasCaseInsensitiveHeader(headers: dict[str, str], name: str) -> bool:
    target = name.lower()
    return any(existing.lower() == target for existing in headers)


@dataclass(slots=True)
class Ef2Entry:
    """Single download entry represented by an IDM .ef2 block or ef2:// URI."""

    url: str
    cookie: str = ""
    referer: str = ""
    userAgent: str = ""
    username: str = ""
    password: str = ""
    postdata: str = ""
    description: str = ""
    filename: str = ""
    outputFolder: str = ""
    extraHeaders: dict[str, str] = field(default_factory=dict)

    @property
    def scheme(self) -> str:
        return urlScheme(self.url)

    def effectiveUrl(self) -> str:
        """Return URL with FTP credentials embedded when applicable."""
        if self.scheme not in FTP_SCHEMES or not self.username:
            return self.url
        parsed = urlparse(self.url)
        if parsed.username is not None or not parsed.hostname:
            return self.url
        user = quote(self.username, safe="")
        auth = f"{user}:{quote(self.password, safe='')}" if self.password else user
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        netloc = f"{auth}@{host}" + (f":{parsed.port}" if parsed.port else "")
        return urlunparse(parsed._replace(netloc=netloc))

    def buildHeaders(self, baseHeaders: dict[str, str] | None = None) -> dict[str, str]:
        """Merge base headers with entry-specific headers (entry wins case-insensitively)."""
        merged: dict[str, str] = dict(baseHeaders) if baseHeaders else {}

        for name, value in self.extraHeaders.items():
            if name and value:
                _setCaseInsensitiveHeader(merged, name, value)

        if self.referer:
            _setCaseInsensitiveHeader(merged, "referer", self.referer)
        if self.cookie:
            _setCaseInsensitiveHeader(merged, "cookie", self.cookie)
        if self.userAgent:
            _setCaseInsensitiveHeader(merged, "user-agent", self.userAgent)

        if (
            self.scheme in HTTP_SCHEMES
            and self.username
            and not _hasCaseInsensitiveHeader(merged, "authorization")
        ):
            parsed = urlparse(self.url)
            if parsed.username is None:
                token = base64.b64encode(f"{self.username}:{self.password}".encode("utf-8")).decode("ascii")
                _setCaseInsensitiveHeader(merged, "authorization", f"Basic {token}")

        return merged

    def displayName(self, index: int = 0) -> str:
        """Best-effort human-readable filename before remote probing."""
        if self.filename.strip():
            return self.filename.strip()
        parsed = urlparse(self.url)
        path = parsed.path.split(";", 1)[0].rstrip("/")
        if path and "/" in path:
            candidate = unquote(path.rsplit("/", 1)[-1]).strip()
            if candidate:
                return candidate
        elif path:
            candidate = unquote(path).strip()
            if candidate:
                return candidate
        host = parsed.hostname or "download"
        return f"{host}_{index + 1}"

    def headerBadges(self) -> list[str]:
        """Short labels summarizing attached headers and metadata for UI display."""
        badges: list[str] = []
        if self.cookie:
            badges.append("Cookie")
        if self.referer:
            badges.append("Referer")
        if self.userAgent:
            badges.append("UA")
        if self.username or _hasCaseInsensitiveHeader(self.extraHeaders, "authorization"):
            badges.append("Auth")
        if self.postdata:
            badges.append("POST")
        if self.filename:
            badges.append("文件名")
        if self.extraHeaders:
            extraCount = sum(
                1 for k in self.extraHeaders
                if k.lower() not in {"authorization"}
            )
            if extraCount:
                badges.append(f"+{extraCount} 标头")
        return badges


def decodeEf2Bytes(raw: bytes) -> str:
    """Decode raw .ef2 file bytes with UTF-8/UTF-16/GB18030 fallback."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    for encoding in ("utf-8-sig", "gb18030", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def _applyField(entry: Ef2Entry, rawKey: str, rawValue: str) -> None:
    key = rawKey.strip().lower()
    value = rawValue.strip()
    if not key or not value:
        return

    match key:
        case "cookie":
            entry.cookie = value
        case "referer" | "referrer":
            entry.referer = value
        case "user-agent" | "useragent" | "ua":
            entry.userAgent = value
        case "username" | "user":
            entry.username = value
        case "password" | "pass":
            entry.password = value
        case "postdata" | "post":
            entry.postdata = value
        case "description" | "desc" | "comment":
            entry.description = value
        case "filename" | "file" | "out":
            entry.filename = value
        case "directory" | "dir" | "folder" | "output":
            entry.outputFolder = value
        case _:
            if _HEADER_NAME_RE.fullmatch(rawKey.strip()):
                _setCaseInsensitiveHeader(entry.extraHeaders, rawKey.strip(), value)


def _parseBlockLines(lines: Sequence[str]) -> Ef2Entry | None:
    cleaned = [line.strip() for line in lines if line.strip()]
    if not cleaned:
        return None

    first = cleaned[0]
    url = ""
    restStart = 1

    if isSupportedUrl(first):
        url = first
    else:
        key, sep, value = first.partition(":")
        if sep and key.strip().lower() in {"url", "link", "address"} and isSupportedUrl(value.strip()):
            url = value.strip()
        else:
            # Scan remaining lines in case metadata appeared before the URL
            for idx, line in enumerate(cleaned):
                if isSupportedUrl(line):
                    url = line
                    cleaned = [*cleaned[:idx], *cleaned[idx + 1 :]]
                    restStart = 0
                    break
                k, s, v = line.partition(":")
                if s and k.strip().lower() in {"url", "link", "address"} and isSupportedUrl(v.strip()):
                    url = v.strip()
                    cleaned = [*cleaned[:idx], *cleaned[idx + 1 :]]
                    restStart = 0
                    break

    if not url:
        return None

    entry = Ef2Entry(url=url)
    for line in cleaned[restStart:]:
        key, sep, value = line.partition(":")
        if not sep:
            continue
        _applyField(entry, key, value)
    return entry


def parseEf2Text(text: str) -> list[Ef2Entry]:
    """Parse native IDM .ef2 text content into a list of Ef2Entry objects."""
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    entries: list[Ef2Entry] = []
    inBlock = False
    blockLines: list[str] = []

    for rawLine in normalized.split("\n"):
        stripped = rawLine.strip()
        if not inBlock:
            if not stripped:
                continue
            if stripped == "<":
                inBlock = True
                blockLines = []
                continue
            if stripped.startswith("<"):
                inner = stripped[1:].strip()
                if inner.endswith(">") and isSupportedUrl(inner[:-1].strip()):
                    if entry := _parseBlockLines([inner[:-1].strip()]):
                        entries.append(entry)
                    continue
                inBlock = True
                blockLines = [inner] if inner else []
                continue
            # Ignore stray lines outside < ... > blocks
            continue

        if stripped == ">":
            if entry := _parseBlockLines(blockLines):
                entries.append(entry)
            blockLines = []
            inBlock = False
            continue

        # Handle unclosed previous block followed directly by a new '<'
        if stripped == "<":
            if entry := _parseBlockLines(blockLines):
                entries.append(entry)
            blockLines = []
            continue

        blockLines.append(rawLine)

    # Tolerate truncated final block missing trailing '>'
    if inBlock and blockLines:
        if entry := _parseBlockLines(blockLines):
            entries.append(entry)

    return entries


def parseEf2Bytes(raw: bytes) -> list[Ef2Entry]:
    """Decode and parse an .ef2 byte payload."""
    return parseEf2Text(decodeEf2Bytes(raw))


def isEf2Uri(text: str) -> bool:
    return text.strip().lower().startswith("ef2://")


def _decodeBase64Payload(payload: str) -> str:
    cleaned = unquote(payload).strip().rstrip("/")
    cleaned = "".join(cleaned.split())
    if not cleaned:
        raise ValueError("ef2:// 链接内容为空")
    # Support both standard and URL-safe base64, with or without '=' padding
    normalized = cleaned.replace("-", "+").replace("_", "/")
    padded = normalized + "=" * (-len(normalized) % 4)
    try:
        raw = base64.b64decode(padded, validate=False)
    except (binascii.Error, ValueError) as e:
        raise ValueError("ef2:// 链接的 Base64 编码无效") from e
    if not raw:
        raise ValueError("ef2:// 链接解码后为空")
    return decodeEf2Bytes(raw)


def _tokenizeEf2CliLine(line: str) -> list[str]:
    """Split a MotooriKashin/ef2 command line preserving Windows backslashes."""
    tokens: list[str] = []
    buf: list[str] = []
    quoteChar: str | None = None
    hasToken = False
    i = 0
    n = len(line)

    while i < n:
        ch = line[i]
        if quoteChar is not None:
            if ch == "\\" and i + 1 < n and line[i + 1] == quoteChar:
                buf.append(quoteChar)
                i += 2
                continue
            if ch == quoteChar:
                quoteChar = None
                i += 1
                continue
            buf.append(ch)
            i += 1
            continue

        if ch in {'"', "'"}:
            quoteChar = ch
            hasToken = True
            i += 1
            continue
        if ch.isspace():
            if hasToken:
                tokens.append("".join(buf))
                buf.clear()
                hasToken = False
            i += 1
            continue
        buf.append(ch)
        hasToken = True
        i += 1

    if hasToken:
        tokens.append("".join(buf))
    return tokens


def _parseEf2CliArgs(text: str) -> list[Ef2Entry]:
    """Parse MotooriKashin/ef2 style CLI argument string (preserving Windows backslashes)."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    entries: list[Ef2Entry] = []
    current: dict[str, object] = {}

    def flushCurrent() -> None:
        url = str(current.get("url") or "").strip()
        if url and isSupportedUrl(url):
            entry = Ef2Entry(
                url=url,
                cookie=str(current.get("cookie") or ""),
                referer=str(current.get("referer") or ""),
                userAgent=str(current.get("userAgent") or ""),
                username=str(current.get("username") or ""),
                password=str(current.get("password") or ""),
                postdata=str(current.get("postdata") or ""),
                description=str(current.get("description") or ""),
                filename=str(current.get("filename") or ""),
                outputFolder=str(current.get("outputFolder") or ""),
                extraHeaders=dict(current.get("extraHeaders") or {}),
            )
            entries.append(entry)
        current.clear()

    for line in normalized.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if isSupportedUrl(stripped):
            flushCurrent()
            entries.append(Ef2Entry(url=stripped))
            continue

        tokens = _tokenizeEf2CliLine(stripped)
        idx = 0
        while idx < len(tokens):
            token = tokens[idx]
            if token in _EF2_URI_BOOL_FLAGS:
                idx += 1
                continue

            fieldName = _EF2_URI_VALUE_FLAGS.get(token)
            if fieldName is None:
                # Handle --flag=value form
                flag, eq, inlineVal = token.partition("=")
                fieldName = _EF2_URI_VALUE_FLAGS.get(flag) if eq else None
                if fieldName is not None:
                    value = _stripMatchingQuotes(inlineVal)
                    idx += 1
                elif isSupportedUrl(token) and "url" not in current:
                    current["url"] = token
                    idx += 1
                    continue
                else:
                    idx += 1
                    continue
            else:
                if idx + 1 >= len(tokens):
                    break
                value = tokens[idx + 1]
                idx += 2

            if fieldName == "url":
                if "url" in current:
                    flushCurrent()
                current["url"] = value.strip()
            elif fieldName == "header":
                k, sep, v = value.partition(":")
                if sep:
                    kLower = k.strip().lower()
                    if kLower == "cookie":
                        current["cookie"] = v.strip()
                    elif kLower in {"referer", "referrer"}:
                        current["referer"] = v.strip()
                    elif kLower == "user-agent":
                        current["userAgent"] = v.strip()
                    elif _HEADER_NAME_RE.fullmatch(k.strip()):
                        extra = dict(current.get("extraHeaders") or {})
                        _setCaseInsensitiveHeader(extra, k.strip(), v.strip())
                        current["extraHeaders"] = extra
            else:
                current[fieldName] = value.strip()

        flushCurrent()

    flushCurrent()
    return entries


def parseEf2Uri(uri: str) -> list[Ef2Entry]:
    """Parse an ef2:// protocol URI into one or more Ef2Entry objects."""
    stripped = uri.strip()
    if not isEf2Uri(stripped):
        raise ValueError("不是有效的 ef2:// 链接")

    payload = stripped[6:]
    if payload.lower().startswith("websocket:"):
        raise ValueError("ef2://websocket 控制协议不包含下载任务")

    decoded = _decodeBase64Payload(payload).strip()
    if not decoded:
        raise ValueError("ef2:// 链接内容为空")

    if "<" in decoded and ">" in decoded:
        entries = parseEf2Text(decoded)
        if entries:
            return entries

    if isSupportedUrl(decoded):
        return [Ef2Entry(url=decoded)]

    entries = _parseEf2CliArgs(decoded)
    if not entries:
        raise ValueError("无法从 ef2:// 链接中解析出有效的下载任务")
    return entries


def parseEf2Input(text: str) -> list[Ef2Entry]:
    """Auto-detect and parse raw .ef2 blocks and/or one or more ef2:// URI lines."""
    stripped = text.strip()
    if not stripped:
        return []

    entries: list[Ef2Entry] = []
    if "<" in stripped:
        entries.extend(parseEf2Text(stripped))

    for line in stripped.splitlines():
        candidate = line.strip()
        if isEf2Uri(candidate):
            try:
                entries.extend(parseEf2Uri(candidate))
            except ValueError:
                continue

    return entries


def serializeEf2Entry(
    entry: Ef2Entry,
    *,
    includeExtraHeaders: bool = True,
    includeFilename: bool = False,
    includeOutputFolder: bool = False,
    lineEnding: str = CRLF,
) -> str:
    """Serialize a single Ef2Entry into an IDM .ef2 block."""
    url = _sanitizeLineValue(entry.url)
    if not url:
        return ""

    lines = ["<", url]
    if includeExtraHeaders and entry.referer:
        lines.append(f"referer: {_sanitizeLineValue(entry.referer)}")
    if entry.cookie:
        lines.append(f"cookie: {_sanitizeLineValue(entry.cookie)}")
    if includeExtraHeaders and entry.userAgent:
        lines.append(f"User-Agent: {_sanitizeLineValue(entry.userAgent)}")
    if entry.username:
        lines.append(f"username: {_sanitizeLineValue(entry.username)}")
    if entry.password:
        lines.append(f"password: {_sanitizeLineValue(entry.password)}")
    if entry.postdata:
        lines.append(f"postdata: {_sanitizeLineValue(entry.postdata)}")
    if entry.description:
        lines.append(f"description: {_sanitizeLineValue(entry.description)}")
    if includeFilename and entry.filename:
        lines.append(f"filename: {_sanitizeLineValue(entry.filename)}")
    if includeOutputFolder and entry.outputFolder:
        lines.append(f"directory: {_sanitizeLineValue(entry.outputFolder)}")
    if includeExtraHeaders:
        for name, value in entry.extraHeaders.items():
            cleanName = _sanitizeLineValue(name)
            cleanVal = _sanitizeLineValue(value)
            if cleanName and cleanVal and _HEADER_NAME_RE.fullmatch(cleanName):
                lines.append(f"{cleanName}: {cleanVal}")
    lines.append(">")
    return lineEnding.join(lines) + lineEnding


def serializeEf2Entries(
    entries: Iterable[Ef2Entry],
    *,
    includeExtraHeaders: bool = True,
    includeFilename: bool = False,
    includeOutputFolder: bool = False,
    lineEnding: str = CRLF,
) -> str:
    """Serialize multiple Ef2Entry items into an IDM .ef2 text document."""
    blocks = [
        block
        for entry in entries
        if (
            block := serializeEf2Entry(
                entry,
                includeExtraHeaders=includeExtraHeaders,
                includeFilename=includeFilename,
                includeOutputFolder=includeOutputFolder,
                lineEnding=lineEnding,
            )
        )
    ]
    return "".join(blocks)


def encodeEf2Bytes(
    entries: Iterable[Ef2Entry],
    *,
    encoding: str = "utf-8",
    includeExtraHeaders: bool = True,
    includeFilename: bool = False,
    includeOutputFolder: bool = False,
    lineEnding: str = CRLF,
) -> bytes:
    """Serialize Ef2Entry items and encode to bytes for saving as an .ef2 file."""
    text = serializeEf2Entries(
        entries,
        includeExtraHeaders=includeExtraHeaders,
        includeFilename=includeFilename,
        includeOutputFolder=includeOutputFolder,
        lineEnding=lineEnding,
    )
    errors = "strict" if encoding.lower().startswith("utf") else "replace"
    return text.encode(encoding, errors=errors)


def _quoteCliValue(value: str) -> str:
    cleaned = _sanitizeLineValue(value)
    if not cleaned:
        return '""'
    if any(ch.isspace() for ch in cleaned) or '"' in cleaned or "'" in cleaned:
        escaped = cleaned.replace('"', '\\"')
        return f'"{escaped}"'
    return cleaned


def encodeEf2Uri(
    entry: Ef2Entry,
    *,
    includeExtraHeaders: bool = True,
    includeFilename: bool = True,
    includeOutputFolder: bool = False,
) -> str:
    """Encode an Ef2Entry as a MotooriKashin/ef2 compatible ef2://<base64> URI."""
    parts: list[str] = ["-u", _quoteCliValue(entry.url)]
    if includeExtraHeaders and entry.referer:
        parts.extend(["-r", _quoteCliValue(entry.referer)])
    if includeExtraHeaders and entry.userAgent:
        parts.extend(["-a", _quoteCliValue(entry.userAgent)])
    if entry.cookie:
        parts.extend(["-c", _quoteCliValue(entry.cookie)])
    if includeFilename and entry.filename:
        parts.extend(["-s", _quoteCliValue(entry.filename)])
    if includeOutputFolder and entry.outputFolder:
        parts.extend(["-o", _quoteCliValue(entry.outputFolder)])
    if entry.postdata:
        parts.extend(["-d", _quoteCliValue(entry.postdata)])
    if entry.username:
        parts.extend(["-U", _quoteCliValue(entry.username)])
    if entry.password:
        parts.extend(["-P", _quoteCliValue(entry.password)])
    if includeExtraHeaders:
        for name, value in entry.extraHeaders.items():
            if name and value:
                parts.extend(["-H", _quoteCliValue(f"{name}: {value}")])

    rawCommand = " ".join(parts)
    encoded = base64.b64encode(rawCommand.encode("utf-8")).decode("ascii")
    return f"ef2://{encoded}"
