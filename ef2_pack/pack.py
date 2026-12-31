from __future__ import annotations

import asyncio
import re
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from loguru import logger

from app.client import buildClient, toEmulation
from app.config.cfg import cfg
from app.i18n import N
from app.models.pack import FeaturePack, FileType, PackPage, TaskParser, UriScheme
from app.models.task import (
    RemoteFile,
    ResourceTaskOptions,
    SpecialFileSize,
    Task,
    TaskError,
    TaskOptions,
)
from app.platform.filesystem import localFilePath, splitStemExt, toSafeFilename
from http_pack.pack import buildTask as buildHttpTask, probe as probeHttp

from .config import ef2Config
from .parser import (
    HTTP_SCHEMES,
    Ef2Entry,
    isEf2Uri,
    parseEf2Bytes,
    parseEf2Uri,
)
from .task import Ef2BatchTask, Ef2File, Ef2ItemStep

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget
    from app.view.cards.draft_cards import DraftCard
    from app.view.cards.task_cards import TaskCard
    from app.view.components.option_cards import OptionCard
    from app.view.dialogs.task_drawer import DetailCard

EF2_SUFFIXES = {".ef2"}
EF2_CONTENT_TYPES = {"application/x-idm-ef2", "application/ef2"}
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def resolveLocalEf2Path(rawUrl: str) -> Path | None:
    """Resolve file:// URI or direct filesystem path pointing to an existing .ef2 file."""
    cleaned = rawUrl.strip().strip('"').strip("'")
    if not cleaned:
        return None
    if path := localFilePath(cleaned, EF2_SUFFIXES):
        return path
    if not cleaned.lower().startswith(("http://", "https://", "ftp://", "ftps://", "ef2://", "file://")):
        try:
            candidate = Path(cleaned)
            if candidate.suffix.lower() in EF2_SUFFIXES and candidate.is_file():
                return candidate
        except OSError:
            return None
    return None


def resolveEntryOutputFolder(entry: Ef2Entry, fallback: Path) -> Path:
    """Apply entry.outputFolder only when enabled and compatible with the host OS."""
    if not ef2Config.applyEf2OutputFolder.value or not entry.outputFolder.strip():
        return fallback
    raw = entry.outputFolder.strip()
    if sys.platform != "win32" and (_WINDOWS_DRIVE_RE.match(raw) or raw.startswith("\\\\")):
        return fallback
    try:
        candidate = Path(raw).expanduser()
        return candidate if candidate.is_absolute() else (fallback / candidate)
    except OSError:
        return fallback


def deduplicateFilenames(rawNames: Sequence[str]) -> list[str]:
    """Sanitize and deduplicate filenames case-insensitively to prevent overwrites."""
    used: set[str] = set()
    result: list[str] = []
    for index, raw in enumerate(rawNames):
        safe = toSafeFilename(raw, fallback=f"file_{index + 1}")
        stem, ext = splitStemExt(safe)
        candidate = safe
        counter = 1
        while candidate.lower() in used:
            candidate = f"{stem}({counter}){ext}"
            counter += 1
        used.add(candidate.lower())
        result.append(candidate)
    return result


async def buildTaskForSingleEntry(
    pack: FeaturePack,
    entry: Ef2Entry,
    options: TaskOptions,
    *,
    shouldProbe: bool | None = None,
) -> Task:
    """Create a native Ghost Downloader Task (HttpTask / FtpTask / etc.) for a single Ef2Entry."""
    probeEnabled = ef2Config.probeOnImport.value if shouldProbe is None else shouldProbe
    mergedHeaders = entry.buildHeaders(options.headers)
    effectiveUrl = entry.effectiveUrl()
    userAgent = entry.userAgent or options.userAgent
    outputFolder = resolveEntryOutputFolder(entry, options.outputFolder)

    if entry.scheme in HTTP_SCHEMES and not probeEnabled:
        fallbackName = toSafeFilename(entry.displayName(0), fallback="download")
        remote = RemoteFile(
            name=fallbackName,
            fileSize=SpecialFileSize.UNKNOWN,
            canUseRangeRequests=False,
        )
        directOptions = ResourceTaskOptions(
            url=effectiveUrl,
            outputFolder=outputFolder,
            headers=mergedHeaders,
            clientProfile=options.clientProfile,
            userAgent=userAgent,
            sourceUserAgent=options.sourceUserAgent,
            subworkerCount=options.subworkerCount,
            file=remote,
            name=fallbackName,
        )
        return buildHttpTask(directOptions)

    delegatedOptions = replace(
        options,
        url=effectiveUrl,
        outputFolder=outputFolder,
        headers=mergedHeaders,
        userAgent=userAgent,
        file=None,
    )
    task = await pack.parse(delegatedOptions)
    if entry.filename.strip():
        task.setName(entry.filename.strip())
    return task


async def buildBatchTaskFromEntries(
    entries: Sequence[Ef2Entry],
    *,
    batchName: str,
    sourceUrl: str,
    options: TaskOptions,
    sourceFormat: str = "ef2",
    shouldProbe: bool | None = None,
) -> Ef2BatchTask:
    """Build a multi-file Ef2BatchTask from 2+ Ef2Entry items."""
    httpEntries = [entry for entry in entries if entry.scheme in HTTP_SCHEMES]
    if not httpEntries:
        raise TaskError("EF2 批量任务仅支持 HTTP/HTTPS 链接（FTP 链接请在 IDM EF2 页面拆分导入）")

    probeEnabled = ef2Config.probeOnImport.value if shouldProbe is None else shouldProbe
    probedFiles: list[RemoteFile | None] = [None] * len(httpEntries)

    if probeEnabled:
        semaphore = asyncio.Semaphore(max(1, ef2Config.probeConcurrency.value))

        async def probeOne(idx: int, entry: Ef2Entry) -> None:
            async with semaphore:
                mergedHeaders = entry.buildHeaders(options.headers)
                try:
                    probedFiles[idx] = await probeHttp(
                        TaskOptions(
                            url=entry.url,
                            outputFolder=options.outputFolder,
                            headers=mergedHeaders,
                            clientProfile=options.clientProfile,
                            userAgent=entry.userAgent or options.userAgent,
                            sourceUserAgent=options.sourceUserAgent,
                            subworkerCount=options.subworkerCount,
                        )
                    )
                except Exception as e:
                    logger.warning("EF2 条目探测失败，将保留并在下载时重试 {}: {}", entry.url, repr(e))

        await asyncio.gather(*(probeOne(i, entry) for i, entry in enumerate(httpEntries)))

    rawNames = [
        entry.filename.strip() or (remote.name if remote is not None else entry.displayName(i))
        for i, (entry, remote) in enumerate(zip(httpEntries, probedFiles))
    ]
    uniqueNames = deduplicateFilenames(rawNames)

    ef2Files: list[Ef2File] = []
    steps: list[Ef2ItemStep] = []
    for idx, (entry, remote, relPath) in enumerate(zip(httpEntries, probedFiles, uniqueNames)):
        mergedHeaders = entry.buildHeaders(options.headers)
        userAgent = entry.userAgent or options.userAgent
        fileSize = remote.fileSize if remote is not None and remote.fileSize > 0 else 0
        canRange = remote.canUseRangeRequests if remote is not None else True
        lastModified = remote.lastModified if remote is not None else ""

        ef2File = Ef2File(
            index=idx,
            relativePath=relPath,
            size=fileSize,
            selected=True,
            url=entry.url,
            headers=mergedHeaders,
            userAgent=userAgent,
            clientProfile=options.clientProfile,
            canUseRangeRequests=canRange,
            lastModified=lastModified,
            username=entry.username,
            password=entry.password,
            postdata=entry.postdata,
            description=entry.description,
        )
        ef2Files.append(ef2File)

        steps.append(
            Ef2ItemStep(
                stepIndex=idx + 1,
                fileIndex=idx,
                url=entry.url,
                fileSize=remote.fileSize if remote is not None else 0,
                headers=dict(mergedHeaders),
                clientProfile=options.clientProfile,
                userAgent=userAgent,
                subworkerCount=options.subworkerCount,
                canUseRangeRequests=canRange,
                lastModified=lastModified,
                isProbed=remote is not None,
            )
        )

    safeBatchName = toSafeFilename(batchName, fallback="ef2_batch")
    return Ef2BatchTask(
        name=safeBatchName,
        url=sourceUrl,
        fileSize=sum(f.size for f in ef2Files if f.size > 0),
        outputFolder=options.outputFolder,
        files=ef2Files,
        steps=steps,
        sourceFormat=sourceFormat,
    )


class Ef2Parser(TaskParser):
    priority = 15

    def match(self, options: TaskOptions) -> bool:
        if options.isProbed:
            return (
                ef2Config.shouldParseOnlineEf2.value
                and options.file is not None
                and options.file.matchType(EF2_SUFFIXES, EF2_CONTENT_TYPES)
            )
        url = options.url.strip()
        if isEf2Uri(url):
            return True
        return resolveLocalEf2Path(url) is not None

    def matchPassive(self, options: TaskOptions) -> bool:
        return isEf2Uri(options.url.strip())

    async def parse(self, options: TaskOptions) -> Task:
        rawUrl = options.url.strip()
        entries: list[Ef2Entry]
        batchName = "ef2_batch"
        sourceUrl = rawUrl
        sourceFormat = "ef2"

        if options.isProbed:
            emulation = toEmulation(options.clientProfile or cfg.clientProfile.value, options.sourceUserAgent)
            client = buildClient(
                emulation=emulation,
                headers=options.headers or None,
                userAgent=options.userAgent or None,
                sourceUserAgent=options.sourceUserAgent,
                timeout=30,
            )
            try:
                response = await client.get(rawUrl, headers={"accept-encoding": "identity"})
                try:
                    response.raise_for_status()
                    rawBytes = bytes(await response.bytes())
                finally:
                    response.close()
            finally:
                client.close()
            entries = parseEf2Bytes(rawBytes)
            batchName = Path(options.file.name).stem if options.file else Path(urlparse(rawUrl).path).stem or "ef2_batch"
        elif isEf2Uri(rawUrl):
            try:
                entries = parseEf2Uri(rawUrl)
            except ValueError as e:
                raise TaskError("无法解析 ef2:// 链接：{detail}", detail=str(e)) from e
            sourceFormat = "ef2_uri"
            batchName = entries[0].displayName(0) if entries else "ef2_uri_batch"
        else:
            localPath = resolveLocalEf2Path(rawUrl)
            if localPath is None:
                raise TaskError("找不到本地 .ef2 文件：{path}", path=rawUrl)
            rawBytes = await asyncio.to_thread(localPath.resolve().read_bytes)
            entries = parseEf2Bytes(rawBytes)
            batchName = localPath.stem or "ef2_batch"
            sourceUrl = str(localPath.resolve())

        if not entries:
            raise TaskError("该 .ef2 文件中没有可识别的下载链接")

        if len(entries) == 1:
            return await buildTaskForSingleEntry(self.pack, entries[0], options)

        return await buildBatchTaskFromEntries(
            entries,
            batchName=batchName,
            sourceUrl=sourceUrl,
            options=options,
            sourceFormat=sourceFormat,
        )


class Ef2Pack(FeaturePack):
    packId = "ef2"
    capturedLinks = N("Ef2Pack", "IDM EF2 协议链接")
    config = ef2Config
    parsers = [Ef2Parser]

    def taskCardClass(self, task: Task) -> type[TaskCard] | None:
        from .cards import Ef2TaskCard
        return Ef2TaskCard

    def draftCardClass(self, task: Task) -> type[DraftCard] | None:
        from .cards import Ef2DraftCard
        return Ef2DraftCard

    def optionCards(self, task: Task, parent: QWidget | None = None) -> list[OptionCard]:
        from app.view.components.option_cards import OutputFolderCard, SubworkerCountCard

        subworker = task.steps[0].subworkerCount if task.steps and hasattr(task.steps[0], "subworkerCount") else 0
        return [
            OutputFolderCard(parent, initial=task.outputFolder),
            SubworkerCountCard(parent, initial=subworker),
        ]

    def detailCards(self, task: Task, parent: QWidget | None = None) -> list[DetailCard]:
        from .cards import Ef2DetailCard
        return [Ef2DetailCard(task, parent)]

    def fileTypes(self) -> list[FileType]:
        return [
            FileType(
                extensions=(".ef2",),
                displayName=N("Ef2Pack", "IDM 批量下载文件"),
                mimeType="application/x-idm-ef2",
                icon="ef2",
            ),
        ]

    def uriSchemes(self) -> list[UriScheme]:
        return [UriScheme("ef2", "IDM EF2")]

    def pages(self) -> list[type[PackPage]]:
        from .page import Ef2Page
        return [Ef2Page]
