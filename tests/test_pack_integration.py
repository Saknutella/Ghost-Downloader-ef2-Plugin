from __future__ import annotations

import asyncio
from functools import singledispatchmethod
import importlib.util
import sys
import tempfile
import types
import unittest
from dataclasses import dataclass, field, replace
from enum import IntEnum, auto
from pathlib import Path
from unittest.mock import patch

from ef2_pack.exporter import exportTasksToEf2Text
from ef2_pack.parser import CRLF, Ef2Entry, encodeEf2Uri, parseEf2Text

PACK_DIR = Path(__file__).resolve().parent.parent / "ef2_pack"


def _buildHostStubs():
    """Minimal Ghost Downloader 3 host API stubs matching app.models & http_pack contracts."""
    modules: dict[str, types.ModuleType] = {}

    def makeMod(name: str) -> types.ModuleType:
        mod = types.ModuleType(name)
        modules[name] = mod
        return mod

    # loguru
    loguru = makeMod("loguru")
    loguru.logger = types.SimpleNamespace(
        debug=lambda *a, **k: None,
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
    )

    # app.* package hierarchy
    for pkg in ("app", "app.config", "app.models", "app.platform", "http_pack"):
        mod = makeMod(pkg)
        mod.__path__ = []  # type: ignore[attr-defined]

    # app.i18n
    i18n = makeMod("app.i18n")
    i18n.N = lambda ctx, text: text

    # app.config.cfg
    cfgMod = makeMod("app.config.cfg")

    class ConfigItem:
        def __init__(self, group, name, default, validator=None):
            self.key = f"{group}.{name}"
            self.value = default
            self.defaultValue = default
            self.validator = validator

    class OptionsConfigItem(ConfigItem):
        pass

    class RangeConfigItem(ConfigItem):
        pass

    cfgMod.ConfigItem = ConfigItem
    cfgMod.OptionsConfigItem = OptionsConfigItem
    cfgMod.RangeConfigItem = RangeConfigItem
    cfgMod.BoolValidator = lambda: object()
    cfgMod.OptionsValidator = lambda opts: opts
    cfgMod.RangeValidator = lambda lo, hi: (lo, hi)
    cfgMod.cfg = types.SimpleNamespace(
        preBlockNum=types.SimpleNamespace(value=8),
        clientProfile=types.SimpleNamespace(value="auto"),
    )

    # app.platform.filesystem
    fsMod = makeMod("app.platform.filesystem")

    def toSafeFilename(name: str, fallback: str = "file") -> str:
        cleaned = "".join("_" if c in '<>:"/\\|?*' else c for c in str(name or "")).strip().rstrip(". ")
        return cleaned or fallback

    def splitStemExt(name: str) -> tuple[str, str]:
        dot = name.rfind(".")
        return (name[:dot], name[dot:]) if dot > 0 else (name, "")

    def localFilePath(url: str, validSuffixes=None) -> Path | None:
        from urllib.parse import urlparse
        from urllib.request import url2pathname

        parsed = urlparse(url)
        if parsed.scheme != "file":
            return None
        path = Path(url2pathname(parsed.path))
        if not path.is_file():
            return None
        if validSuffixes is not None and path.suffix.lower() not in validSuffixes:
            return None
        return path

    fsMod.toSafeFilename = toSafeFilename
    fsMod.splitStemExt = splitStemExt
    fsMod.localFilePath = localFilePath

    # app.client
    clientMod = makeMod("app.client")
    clientMod.buildClient = lambda **kwargs: None
    clientMod.toEmulation = lambda profile, sourceUa="": None

    # app.models.task
    taskMod = makeMod("app.models.task")

    class TaskStatus(IntEnum):
        WAITING = auto()
        RUNNING = auto()
        PAUSED = auto()
        COMPLETED = auto()
        FAILED = auto()

    class SpecialFileSize(IntEnum):
        NOT_SUPPORTED = -1
        UNKNOWN = 0

    class TaskError(Exception):
        def __init__(self, message: str, **params):
            super().__init__(message)
            self.message = message
            self.params = params

    @dataclass(frozen=True)
    class RemoteFile:
        name: str
        fileSize: int
        canUseRangeRequests: bool
        lastModified: str = ""
        contentType: str = ""

        def matchType(self, suffixes: set[str], contentTypes: set[str]) -> bool:
            suffix = Path(self.name).suffix.lower()
            if suffix:
                return suffix in suffixes
            return self.contentType in contentTypes

    @dataclass(frozen=True)
    class TaskOptions:
        url: str
        outputFolder: Path = Path("/tmp")
        headers: dict[str, str] = field(default_factory=dict)
        clientProfile: str = ""
        userAgent: str = ""
        sourceUserAgent: str = ""
        subworkerCount: int = 8
        file: RemoteFile | None = None

        @property
        def isProbed(self) -> bool:
            return self.file is not None

    @dataclass(frozen=True)
    class ResourceTaskOptions(TaskOptions):
        name: str = ""
        size: int = 0
        canUseRangeRequests: bool = False

    @dataclass(kw_only=True)
    class TaskFile:
        index: int
        relativePath: str
        size: int = 0
        selected: bool = True
        downloadedBytes: int = 0
        completed: bool = False

    @dataclass(kw_only=True)
    class TaskStep:
        stepIndex: int
        fileIndex: int | None = None
        status: TaskStatus = TaskStatus.WAITING
        progress: float = 0
        receivedBytes: int = 0
        speed: int = 0

        def _bindTask(self, task):
            self._task = task

        @property
        def task(self):
            return self._task

        def setOptions(self, options: dict) -> None:
            pass

    @dataclass(kw_only=True, eq=False)
    class Task:
        canEdit = False
        fileType = TaskFile
        name: str
        url: str
        packId: str
        status: TaskStatus = TaskStatus.WAITING
        steps: list = field(default_factory=list)
        outputFolder: Path = Path("/tmp")
        fileSize: int = 0
        files: list | None = None

        def __post_init__(self) -> None:
            self.name = toSafeFilename(self.name, fallback="download")
            for step in self.steps:
                step._bindTask(self)

        @property
        def outputPath(self) -> str:
            return str(self.outputFolder / self.name)

        @property
        def isOutputFolder(self) -> bool:
            return len(self.files or []) > 1

        def toFilePath(self, fileIndex: int | None) -> Path:
            if self.isOutputFolder:
                for f in self.files or []:
                    if f.index == fileIndex:
                        return Path(self.outputPath, f.relativePath)
            return Path(self.outputPath)

        def setName(self, name: str) -> None:
            self.name = toSafeFilename(name, fallback=self.name or "download")

        def addStep(self, step) -> None:
            step._bindTask(self)
            self.steps.append(step)

    taskMod.TaskStatus = TaskStatus
    taskMod.SpecialFileSize = SpecialFileSize
    taskMod.TaskError = TaskError
    taskMod.RemoteFile = RemoteFile
    taskMod.TaskOptions = TaskOptions
    taskMod.ResourceTaskOptions = ResourceTaskOptions
    taskMod.TaskFile = TaskFile
    taskMod.TaskStep = TaskStep
    taskMod.Task = Task

    # app.models.pack
    packMod = makeMod("app.models.pack")

    @dataclass(frozen=True)
    class FileType:
        extensions: tuple[str, ...]
        displayName: str
        mimeType: str
        icon: str

    @dataclass(frozen=True)
    class UriScheme:
        scheme: str
        displayName: str

    class TaskParser:
        priority: int = 100

        def __init__(self, pack=None):
            self.pack = pack

    class PackConfig:
        pass

    class PackPage:
        pass

    class FeaturePack:
        packId = ""
        parsers = []

        def __init__(self, services=None):
            self._services = services

    packMod.FileType = FileType
    packMod.UriScheme = UriScheme
    packMod.TaskParser = TaskParser
    packMod.PackConfig = PackConfig
    packMod.PackPage = PackPage
    packMod.FeaturePack = FeaturePack

    # http_pack.task & http_pack.pack
    httpTaskMod = makeMod("http_pack.task")

    @dataclass(kw_only=True)
    class HttpTaskStep(TaskStep):
        url: str = ""
        fileSize: int = 0
        headers: dict[str, str] = field(default_factory=dict)
        clientProfile: str = ""
        userAgent: str = ""
        subworkerCount: int = 8
        canUseRangeRequests: bool = False
        lastModified: str = ""

        async def run(self, reportSpeed, waitForSpeedLimit):
            pass

    @dataclass(kw_only=True, eq=False)
    class HttpTask(Task):
        packId: str = "http"

    httpTaskMod.HttpTaskStep = HttpTaskStep
    httpTaskMod.HttpTask = HttpTask

    httpPackMod = makeMod("http_pack.pack")

    async def fakeProbe(options: TaskOptions) -> RemoteFile:
        tail = options.url.rsplit("/", 1)[-1] or "remote.bin"
        return RemoteFile(name=tail, fileSize=2048, canUseRangeRequests=True, lastModified="Wed, 21 Oct 2026 07:28:00 GMT")

    def fakeBuildTask(options: TaskOptions) -> HttpTask:
        name = options.name if isinstance(options, ResourceTaskOptions) and options.name else options.file.name
        task = HttpTask(name=name, url=options.url, fileSize=options.file.fileSize, outputFolder=options.outputFolder)
        task.addStep(
            HttpTaskStep(
                stepIndex=1,
                url=options.url,
                fileSize=options.file.fileSize,
                headers=dict(options.headers),
                userAgent=options.userAgent,
                subworkerCount=options.subworkerCount,
                canUseRangeRequests=options.file.canUseRangeRequests,
            )
        )
        return task

    httpPackMod.probe = fakeProbe
    httpPackMod.buildTask = fakeBuildTask

    return modules


class TestPackIntegration(unittest.TestCase):
    def _loadPack(self):
        stubs = _buildHostStubs()
        saved = {k: sys.modules.get(k) for k in list(stubs) + ["ef2_pack", "ef2_pack.config", "ef2_pack.task", "ef2_pack.parser", "ef2_pack.exporter"]}
        for name in list(sys.modules):
            if name == "ef2_pack" or name.startswith("ef2_pack."):
                saved[name] = sys.modules.pop(name)
        sys.modules.update(stubs)

        spec = importlib.util.spec_from_file_location(
            "ef2_pack",
            PACK_DIR / "pack.py",
            submodule_search_locations=[str(PACK_DIR)],
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules["ef2_pack"] = module
        spec.loader.exec_module(module)

        def cleanup():
            for name in list(sys.modules):
                if name in stubs or name == "ef2_pack" or name.startswith("ef2_pack."):
                    sys.modules.pop(name, None)
            for k, v in saved.items():
                if v is not None:
                    sys.modules[k] = v

        self.addCleanup(cleanup)
        return module, stubs

    def test_loader_discovery_and_metadata(self) -> None:
        mod, _ = self._loadPack()
        pack = mod.Ef2Pack(services=None)
        self.assertEqual(pack.packId, "ef2")
        self.assertEqual([ft.extensions for ft in pack.fileTypes()], [(".ef2",)])
        self.assertEqual([us.scheme for us in pack.uriSchemes()], ["ef2"])
        self.assertEqual(len(pack.parsers), 1)

    def test_parser_match_and_parse_single_and_batch(self) -> None:
        mod, stubs = self._loadPack()
        TaskOptions = stubs["app.models.task"].TaskOptions
        RemoteFile = stubs["app.models.task"].RemoteFile
        TaskError = stubs["app.models.task"].TaskError
        HttpTask = stubs["http_pack.task"].HttpTask
        HttpTaskStep = stubs["http_pack.task"].HttpTaskStep

        pack = mod.Ef2Pack(services=None)
        delegatedCalls: list = []

        async def fakeDelegatedParse(opts):
            delegatedCalls.append(opts)
            t = HttpTask(name="probed.bin", url=opts.url, fileSize=1024, outputFolder=opts.outputFolder)
            t.addStep(HttpTaskStep(stepIndex=1, url=opts.url, headers=dict(opts.headers), userAgent=opts.userAgent))
            return t

        pack.parse = fakeDelegatedParse
        parser = mod.Ef2Parser(pack)

        with tempfile.TemporaryDirectory() as tmp:
            tmpDir = Path(tmp)

            # 1. Single-entry .ef2 file delegates to native pack.parse with merged Cookie
            singleFile = tmpDir / "single.ef2"
            singleFile.write_text(
                f"<{CRLF}https://store1.gofile.io/download/web/1/one.zip{CRLF}cookie: accountToken=tok1{CRLF}>{CRLF}",
                encoding="utf-8",
            )
            self.assertTrue(parser.match(TaskOptions(url=singleFile.as_uri())))
            self.assertTrue(parser.match(TaskOptions(url=str(singleFile))))
            self.assertFalse(parser.match(TaskOptions(url="https://example.com/normal.zip")))
            self.assertTrue(
                parser.match(
                    TaskOptions(
                        url="https://example.com/list.ef2",
                        file=RemoteFile(name="list.ef2", fileSize=100, canUseRangeRequests=True),
                    )
                )
            )

            singleTask = asyncio.run(
                parser.parse(TaskOptions(url=singleFile.as_uri(), outputFolder=tmpDir, headers={"cookie": "down_ip=1"}))
            )
            self.assertEqual(singleTask.packId, "http")
            self.assertEqual(delegatedCalls[-1].headers["cookie"], "accountToken=tok1")

            # 2. ef2:// URI with custom filename
            uri = encodeEf2Uri(
                Ef2Entry(
                    url="https://example.com/raw",
                    referer="https://example.com/",
                    userAgent="MyUA/1.0",
                    filename="renamed.mp4",
                )
            )
            self.assertTrue(parser.match(TaskOptions(url=uri)))
            self.assertTrue(parser.matchPassive(TaskOptions(url=uri)))
            uriTask = asyncio.run(parser.parse(TaskOptions(url=uri, outputFolder=tmpDir)))
            self.assertEqual(uriTask.name, "renamed.mp4")
            self.assertEqual(delegatedCalls[-1].userAgent, "MyUA/1.0")
            self.assertEqual(delegatedCalls[-1].headers["referer"], "https://example.com/")

            # 3. Multi-entry .ef2 file with duplicate filenames -> Ef2BatchTask + round-trip export
            batchFile = tmpDir / "gofile_folder.ef2"
            batchFile.write_text(
                f"<{CRLF}https://store1.gofile.io/download/web/1/dup.zip{CRLF}cookie: accountToken=tokA{CRLF}>{CRLF}"
                f"<{CRLF}https://store2.gofile.io/download/web/2/dup.zip{CRLF}cookie: accountToken=tokB{CRLF}referer: https://gofile.io/{CRLF}>{CRLF}",
                encoding="utf-8",
            )
            batchTask = asyncio.run(
                parser.parse(TaskOptions(url=batchFile.as_uri(), outputFolder=tmpDir, headers={"cookie": "down_ip=1"}))
            )
            self.assertEqual(batchTask.packId, "ef2")
            self.assertEqual(batchTask.name, "gofile_folder")
            self.assertTrue(batchTask.isOutputFolder)
            self.assertEqual(len(batchTask.files), 2)
            self.assertEqual([f.relativePath for f in batchTask.files], ["dup.zip", "dup(1).zip"])
            self.assertEqual(batchTask.fileSize, 4096)

            # setOptions must NOT clobber per-entry cookies
            batchTask.steps[0].setOptions({"subworkerCount": 16, "headers": {"cookie": "should_not_overwrite"}})
            self.assertEqual(batchTask.steps[0].subworkerCount, 16)
            self.assertEqual(batchTask.steps[0].headers["cookie"], "accountToken=tokA")

            # Export Ef2BatchTask back to .ef2 losslessly
            exportedText, exportedCount, skipped = exportTasksToEf2Text([batchTask])
            self.assertEqual((exportedCount, skipped), (2, 0))
            reparsed = parseEf2Text(exportedText)
            self.assertEqual([e.cookie for e in reparsed], ["accountToken=tokA", "accountToken=tokB"])
            self.assertEqual(reparsed[1].referer, "https://gofile.io/")

            # 4. Empty .ef2 file raises TaskError
            emptyFile = tmpDir / "empty.ef2"
            emptyFile.write_text("", encoding="utf-8")
            with self.assertRaises(TaskError):
                asyncio.run(parser.parse(TaskOptions(url=emptyFile.as_uri(), outputFolder=tmpDir)))

    def test_badge_label_compatible_with_singledispatch_caption_label(self) -> None:
        """Regression test for qfluentwidgets FluentLabelBase @singledispatchmethod __init__."""
        _, stubs = self._loadPack()

        class FakeQWidget:
            def __init__(self, parent=None):
                self._parent = parent

        class FakeFluentLabelBase(FakeQWidget):
            @singledispatchmethod
            def __init__(self, parent=None):
                super().__init__(parent)
                self._text = ""
                self._margins = None
                self._colors = None

            @__init__.register
            def _(self, text: str, parent=None):
                # Mirrors qfluentwidgets/components/widgets/label.py:60
                self.__init__(parent)
                self.setText(text)

            def setText(self, text: str) -> None:
                self._text = text

            def setContentsMargins(self, l, t, r, b) -> None:
                self._margins = (l, t, r, b)

            def setTextColor(self, light, dark) -> None:
                self._colors = (light, dark)

        uiStubs: dict[str, types.ModuleType] = {}

        def makeUiMod(name: str) -> types.ModuleType:
            mod = types.ModuleType(name)
            uiStubs[name] = mod
            return mod

        for pkg in ("PySide6", "app.view", "app.view.components", "app.view.pages"):
            m = makeUiMod(pkg)
            m.__path__ = []  # type: ignore[attr-defined]

        qtCore = makeUiMod("PySide6.QtCore")
        qtCore.QT_TRANSLATE_NOOP = lambda ctx, text: text
        qtCore.QRectF = lambda *a: a
        qtCore.Qt = types.SimpleNamespace(AlignmentFlag=types.SimpleNamespace(), PenStyle=types.SimpleNamespace())
        qtCore.QTimer = object
        qtCore.Signal = lambda *a, **k: None

        qtGui = makeUiMod("PySide6.QtGui")
        qtGui.QColor = lambda *a: a
        qtGui.QFont = types.SimpleNamespace(Weight=types.SimpleNamespace(DemiBold=600))
        qtGui.QPainter = object

        qtWidgets = makeUiMod("PySide6.QtWidgets")
        for clsName in (
            "QApplication", "QFileDialog", "QHBoxLayout", "QSizePolicy",
            "QStackedWidget", "QVBoxLayout",
        ):
            setattr(qtWidgets, clsName, object)
        qtWidgets.QWidget = FakeQWidget

        qfw = makeUiMod("qfluentwidgets")
        qfw.CaptionLabel = FakeFluentLabelBase
        qfw.SimpleCardWidget = FakeQWidget
        qfw.FluentIcon = types.SimpleNamespace(DOCUMENT="doc", SHARE="share")
        qfw.FluentIconBase = object
        qfw.Theme = types.SimpleNamespace(AUTO="auto", DARK="dark", LIGHT="light")
        qfw.isDarkTheme = lambda: False
        qfw.setFont = lambda *a, **k: None
        for clsName in (
            "BodyLabel", "CheckBox", "ComboBox", "IndeterminateProgressBar",
            "InfoBar", "InfoBarIcon", "InfoBarPosition", "SegmentedWidget",
            "PrimaryPushButton", "PushButton", "ToolTipFilter",
        ):
            setattr(qfw, clsName, object)

        cfgMod = stubs["app.config.cfg"]
        cfgMod.currentHeaders = lambda: {}
        cfgMod.currentOutputFolder = lambda: Path("/tmp")
        cfgMod.saveLastOutputFolder = lambda p: None

        fmtMod = makeUiMod("app.format")
        fmtMod.toReadableSize = lambda n: str(n)

        stubs["app.i18n"].toLocalizedError = lambda e: str(e)
        stubs["app.models.task"].toTaskError = lambda e: e

        desktopMod = makeUiMod("app.platform.desktop")
        desktopMod.revealInFolder = lambda p: None

        editorsMod = makeUiMod("app.view.components.editors")
        editorsMod.FolderPicker = object
        editorsMod.addRecentFolder = lambda p: None

        labelsMod = makeUiMod("app.view.components.labels")
        labelsMod.ElidedLabel = object

        scrollMod = makeUiMod("app.view.components.scroll_area")
        scrollMod.ScrollArea = object
        scrollMod.PAGE_MARGIN = 12

        taskPageMod = makeUiMod("app.view.pages.task_page")
        taskPageMod.EmptyStatusWidget = object

        saved = {k: sys.modules.get(k) for k in list(uiStubs) + ["ef2_pack.page"]}
        sys.modules.update(uiStubs)
        try:
            pageSpec = importlib.util.spec_from_file_location("ef2_pack.page", PACK_DIR / "page.py")
            assert pageSpec is not None and pageSpec.loader is not None
            pageMod = importlib.util.module_from_spec(pageSpec)
            sys.modules["ef2_pack.page"] = pageMod
            pageSpec.loader.exec_module(pageMod)

            parentWidget = FakeQWidget()
            badge = pageMod.BadgeLabel("Cookie", parentWidget)
            self.assertEqual(badge._text, "Cookie")
            self.assertIs(badge._parent, parentWidget)

            bareBadge = pageMod.BadgeLabel("Referer")
            self.assertEqual(bareBadge._text, "Referer")
            self.assertIsNone(bareBadge._parent)

            darkSvg = Path(pageMod.Ef2Page.icon.path(qfw.Theme.DARK))
            lightSvg = Path(pageMod.Ef2Page.icon.path(qfw.Theme.LIGHT))
            self.assertTrue(darkSvg.is_file() and darkSvg.name == "nav_dark.svg")
            self.assertTrue(lightSvg.is_file() and lightSvg.name == "nav_light.svg")
        finally:
            for k in list(uiStubs) + ["ef2_pack.page"]:
                sys.modules.pop(k, None)
            for k, v in saved.items():
                if v is not None:
                    sys.modules[k] = v


if __name__ == "__main__":
    unittest.main()
