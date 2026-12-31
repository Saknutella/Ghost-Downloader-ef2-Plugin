from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from loguru import logger

from app.models.task import SpecialFileSize, Task, TaskFile, TaskOptions
from http_pack.pack import probe
from http_pack.task import HttpTaskStep


@dataclass(kw_only=True)
class Ef2File(TaskFile):
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    userAgent: str = ""
    clientProfile: str = ""
    canUseRangeRequests: bool = True
    lastModified: str = ""
    username: str = ""
    password: str = ""
    postdata: str = ""
    description: str = ""


@dataclass(kw_only=True)
class Ef2ItemStep(HttpTaskStep):
    isProbed: bool = False

    @property
    def outputPath(self) -> str:
        return str(self.task.toFilePath(self.fileIndex))

    def setOptions(self, options: dict) -> None:
        # Preserve per-entry headers/cookies while allowing global subworker & profile tuning.
        if "subworkerCount" in options:
            self.subworkerCount = options["subworkerCount"]
        if "clientProfile" in options and options["clientProfile"]:
            self.clientProfile = options["clientProfile"]
        if "userAgent" in options and options["userAgent"] and not self.userAgent:
            self.userAgent = options["userAgent"]

    async def run(
        self,
        reportSpeed: Callable[[int], None],
        waitForSpeedLimit: Callable[[], Awaitable[None]],
    ) -> None:
        if not self.isProbed and self.fileSize <= 0:
            self.isProbed = True
            try:
                remote = await probe(
                    TaskOptions(
                        url=self.url,
                        headers=dict(self.headers),
                        clientProfile=self.clientProfile,
                        userAgent=self.userAgent,
                        subworkerCount=self.subworkerCount,
                    )
                )
                self.fileSize = remote.fileSize
                self.canUseRangeRequests = remote.canUseRangeRequests
                self.lastModified = remote.lastModified
                if isinstance(self.task, Ef2BatchTask):
                    ef2File = self.task.fileByIndex(self.fileIndex)
                    if ef2File is not None and remote.fileSize > 0:
                        ef2File.size = remote.fileSize
                        ef2File.canUseRangeRequests = remote.canUseRangeRequests
                        ef2File.lastModified = remote.lastModified
                        self.task.recalculateSize()
            except Exception as e:
                logger.warning("EF2 条目下载前探测失败，降级为单流直下 {}: {}", self.url, repr(e))
                self.fileSize = SpecialFileSize.UNKNOWN
                self.canUseRangeRequests = False

        await super().run(reportSpeed, waitForSpeedLimit)

    @classmethod
    def fromFile(cls, file: TaskFile, task: Task) -> Ef2ItemStep:
        from app.config.cfg import cfg

        ef2File: Ef2File = file  # type: ignore[assignment]
        return cls(
            stepIndex=ef2File.index + 1,
            fileIndex=ef2File.index,
            url=ef2File.url,
            fileSize=ef2File.size,
            headers=dict(ef2File.headers),
            clientProfile=ef2File.clientProfile,
            userAgent=ef2File.userAgent,
            subworkerCount=cfg.preBlockNum.value,
            canUseRangeRequests=ef2File.canUseRangeRequests,
            lastModified=ef2File.lastModified,
            isProbed=ef2File.size > 0,
        )


@dataclass(kw_only=True, eq=False)
class Ef2BatchTask(Task):
    packId: str = "ef2"
    canEdit = True
    fileType = Ef2File
    sourceFormat: str = "ef2"

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.files:
            existing = {step.fileIndex for step in self.steps if step.fileIndex is not None}
            for file in self.files:
                if file.index not in existing:
                    self.addStep(Ef2ItemStep.fromFile(file, self))

    @property
    def countSelected(self) -> int:
        return sum(1 for file in self.files if file.selected) if self.files else 0

    def fileByIndex(self, fileIndex: int | None) -> Ef2File | None:
        if fileIndex is None or not self.files:
            return None
        for file in self.files:
            if file.index == fileIndex:
                return file  # type: ignore[return-value]
        return None

    def recalculateSize(self) -> None:
        if not self.files:
            return
        knownTotal = sum(file.size for file in self.files if file.selected and file.size > 0)
        self.fileSize = knownTotal
