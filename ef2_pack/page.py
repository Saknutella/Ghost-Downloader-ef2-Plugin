from __future__ import annotations

import asyncio
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QT_TRANSLATE_NOOP as N, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon,
    FluentIconBase,
    IndeterminateProgressBar,
    InfoBar,
    InfoBarIcon,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    SegmentedWidget,
    SimpleCardWidget,
    Theme,
    ToolTipFilter,
    isDarkTheme,
    setFont,
)

from app.config.cfg import cfg, currentHeaders, currentOutputFolder, saveLastOutputFolder
from app.format import toReadableSize
from app.i18n import toLocalizedError
from app.models.pack import PackPage
from app.models.task import Task, TaskError, TaskOptions, TaskStatus, toTaskError
from app.platform.desktop import revealInFolder
from app.view.components.editors import FolderPicker, addRecentFolder
from app.view.components.labels import ElidedLabel
from app.view.components.scroll_area import PAGE_MARGIN, ScrollArea
from app.view.pages.task_page import EmptyStatusWidget

from .config import ef2Config
from .exporter import (
    exportTasksToEf2File,
    exportTasksToEf2Text,
    exportTasksToEf2Uris,
    extractEntriesFromTask,
)
from .pack import buildBatchTaskFromEntries, buildTaskForSingleEntry, resolveLocalEf2Path
from .parser import Ef2Entry, parseEf2Bytes, parseEf2Input

if TYPE_CHECKING:
    from .pack import Ef2Pack

SECONDARY_COLORS = (QColor(96, 96, 96), QColor(206, 206, 206))

_ASSETS_DIR = Path(__file__).resolve().parent / "assets"
_NAV_SVG_DARK = _ASSETS_DIR / "nav_dark.svg"
_NAV_SVG_LIGHT = _ASSETS_DIR / "nav_light.svg"


@lru_cache(maxsize=16)
def _ef2NavRenderer(svgPath: str, fillColor: str):
    from PySide6.QtSvg import QSvgRenderer

    path = Path(svgPath)
    if not path.is_file():
        return None
    raw = path.read_text(encoding="utf-8")
    if fillColor:
        raw = raw.replace('fill="#ffffff"', f'fill="{fillColor}"').replace(
            'fill="#000000"', f'fill="{fillColor}"'
        )
    return QSvgRenderer(raw.encode("utf-8"))


class Ef2NavIcon(FluentIconBase):
    """Theme- and accent-aware Fluent vector icon (< ↓ >) for the sidebar entry."""

    def path(self, theme: Theme = Theme.AUTO) -> str:
        dark = isDarkTheme() if theme == Theme.AUTO else theme == Theme.DARK
        return str(_NAV_SVG_DARK if dark else _NAV_SVG_LIGHT)

    def render(self, painter, rect, theme: Theme = Theme.AUTO, indexes=None, **attributes) -> None:
        fillColor = str(attributes.get("fill") or "")
        renderer = _ef2NavRenderer(self.path(theme), fillColor)
        if renderer is not None:
            renderer.render(painter, QRectF(rect))
            return
        super().render(painter, rect, theme, indexes, **attributes)

STATUS_LABELS: dict[TaskStatus, str] = {
    TaskStatus.WAITING: "等待中",
    TaskStatus.RUNNING: "下载中",
    TaskStatus.PAUSED: "已暂停",
    TaskStatus.COMPLETED: "已完成",
    TaskStatus.FAILED: "失败",
}


def _copyToClipboard(text: str) -> None:
    app = QApplication.instance()
    if app is not None and hasattr(app, "clipboardListener"):
        app.clipboardListener.setText(text)
    elif app is not None:
        QApplication.clipboard().setText(text)


def _resolveTaskService(pack: Ef2Pack, parent: QWidget | None):
    for candidate in (parent, parent.window() if parent is not None else None):
        service = getattr(candidate, "_taskService", None)
        if service is not None and hasattr(service, "tasks"):
            return service
    addFn = getattr(pack, "addTask", None)
    service = getattr(addFn, "__self__", None)
    if service is not None and hasattr(service, "tasks"):
        return service
    return None


def _makeScrollArea(parent: QWidget) -> tuple[ScrollArea, QWidget, QVBoxLayout]:
    scroll = ScrollArea(parent)
    container = QWidget(scroll)
    scroll.setWidget(container)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.enableTransparentBackground()
    container.setStyleSheet(".QWidget { background: transparent }")
    layout = QVBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(6)
    layout.addStretch(1)
    return scroll, container, layout


def _clearCards(layout: QVBoxLayout, cards: list[QWidget]) -> None:
    for card in cards:
        layout.removeWidget(card)
        card.hide()
        card.deleteLater()
    cards.clear()


class BadgeLabel(CaptionLabel):
    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        # FluentLabelBase.__init__ uses @singledispatchmethod whose (str, parent)
        # overload calls self.__init__(parent); pass only parent to super().__init__.
        super().__init__(parent)
        self.setText(text)
        self.setContentsMargins(6, 2, 6, 2)
        self.setTextColor(QColor(68, 68, 68), QColor(216, 216, 216))

    def paintEvent(self, event) -> None:
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 24) if isDarkTheme() else QColor(0, 0, 0, 15))
            painter.drawRoundedRect(self.rect(), 4, 4)
        super().paintEvent(event)


class ImportEntryCard(SimpleCardWidget):
    toggled = Signal(bool)

    def __init__(self, index: int, entry: Ef2Entry, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.entry = entry
        self.searchKey = f"{entry.displayName(index)} {entry.url} {entry.description}".lower()
        self.checkBox = CheckBox(self)
        self.checkBox.setChecked(True)
        self.nameLabel = ElidedLabel(entry.displayName(index), self)
        self.urlLabel = ElidedLabel(entry.url, self)
        self.badges = [BadgeLabel(label, self) for label in entry.headerBadges()]
        self._initWidget()
        self._initLayout()
        self._bind()

    def _initWidget(self) -> None:
        self.setFixedHeight(60)
        self.checkBox.setFixedSize(22, 22)
        setFont(self.nameLabel, 14, QFont.Weight.DemiBold)
        setFont(self.urlLabel, 12)
        self.nameLabel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.urlLabel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.urlLabel.setTextColor(*SECONDARY_COLORS)

        tipLines = [self.entry.url]
        if self.entry.referer:
            tipLines.append(f"Referer: {self.entry.referer}")
        if self.entry.cookie:
            cookiePreview = self.entry.cookie if len(self.entry.cookie) <= 80 else f"{self.entry.cookie[:77]}..."
            tipLines.append(f"Cookie: {cookiePreview}")
        if self.entry.userAgent:
            tipLines.append(f"User-Agent: {self.entry.userAgent}")
        if self.entry.description:
            tipLines.append(f"Description: {self.entry.description}")
        self.setToolTip("\n".join(tipLines))
        self.installEventFilter(ToolTipFilter(self))

    def _initLayout(self) -> None:
        topRow = QHBoxLayout()
        topRow.setContentsMargins(0, 0, 0, 0)
        topRow.setSpacing(6)
        topRow.addWidget(self.nameLabel, 1)
        for badge in self.badges:
            topRow.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)

        textLayout = QVBoxLayout()
        textLayout.setContentsMargins(0, 6, 0, 6)
        textLayout.setSpacing(2)
        textLayout.addLayout(topRow)
        textLayout.addWidget(self.urlLabel)

        root = QHBoxLayout(self)
        root.setContentsMargins(14, 0, 14, 0)
        root.setSpacing(12)
        root.addWidget(self.checkBox, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(textLayout, 1)

    def _bind(self) -> None:
        self.checkBox.toggled.connect(self.toggled.emit)

    def isChecked(self) -> bool:
        return self.checkBox.isChecked()

    def setChecked(self, checked: bool) -> None:
        self.checkBox.setChecked(checked)


class ExportTaskCard(SimpleCardWidget):
    toggled = Signal(bool)

    def __init__(self, task: Task, entries: list[Ef2Entry], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.task = task
        self.entries = entries
        self.searchKey = f"{task.name} {task.url}".lower()
        self.checkBox = CheckBox(self)
        self.checkBox.setChecked(True)
        self.nameLabel = ElidedLabel(task.name, self)
        self.metaLabel = ElidedLabel(self._buildMetaText(), self)
        self.badges = self._buildBadges()
        self._initWidget()
        self._initLayout()
        self._bind()

    def _buildMetaText(self) -> str:
        statusText = STATUS_LABELS.get(self.task.status, self.task.status.name)
        sizeText = toReadableSize(self.task.fileSize) if self.task.fileSize > 0 else "--"
        previewUrl = self.entries[0].url if self.entries else self.task.url
        return f"{statusText} · {sizeText} · {previewUrl}"

    def _buildBadges(self) -> list[BadgeLabel]:
        labels: list[str] = []
        if len(self.entries) > 1:
            labels.append(f"{len(self.entries)} 条链接")
        if any(e.cookie for e in self.entries):
            labels.append("Cookie")
        if any(e.referer for e in self.entries):
            labels.append("Referer")
        if any(e.userAgent for e in self.entries):
            labels.append("UA")
        if any(e.username for e in self.entries):
            labels.append("Auth")
        return [BadgeLabel(text, self) for text in labels]

    def _initWidget(self) -> None:
        self.setFixedHeight(60)
        self.checkBox.setFixedSize(22, 22)
        setFont(self.nameLabel, 14, QFont.Weight.DemiBold)
        setFont(self.metaLabel, 12)
        self.nameLabel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.metaLabel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.metaLabel.setTextColor(*SECONDARY_COLORS)

    def _initLayout(self) -> None:
        topRow = QHBoxLayout()
        topRow.setContentsMargins(0, 0, 0, 0)
        topRow.setSpacing(6)
        topRow.addWidget(self.nameLabel, 1)
        for badge in self.badges:
            topRow.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)

        textLayout = QVBoxLayout()
        textLayout.setContentsMargins(0, 6, 0, 6)
        textLayout.setSpacing(2)
        textLayout.addLayout(topRow)
        textLayout.addWidget(self.metaLabel)

        root = QHBoxLayout(self)
        root.setContentsMargins(14, 0, 14, 0)
        root.setSpacing(12)
        root.addWidget(self.checkBox, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(textLayout, 1)

    def _bind(self) -> None:
        self.checkBox.toggled.connect(self.toggled.emit)

    def isChecked(self) -> bool:
        return self.checkBox.isChecked()

    def setChecked(self, checked: bool) -> None:
        self.checkBox.setChecked(checked)


class ImportTab(QWidget):
    def __init__(self, pack: Ef2Pack, taskService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pack = pack
        self._taskService = taskService
        self._cards: list[ImportEntryCard] = []
        self._sourceTitle = "ef2_batch"
        self._sourceUrl = "ef2://import"
        self._searchText = ""
        self._isImporting = False

        self.openFileButton = PrimaryPushButton(FluentIcon.FOLDER_ADD, self.tr("打开 .ef2 文件"), self)
        self.pasteButton = PushButton(FluentIcon.PASTE, self.tr("从剪贴板导入"), self)
        self.clearButton = PushButton(FluentIcon.DELETE, self.tr("清空"), self)
        self.selectAllButton = PushButton(self.tr("全选"), self)
        self.invertButton = PushButton(self.tr("反选"), self)
        self.countLabel = CaptionLabel(self.tr("未加载条目"), self)

        self.scrollArea, self.scrollContainer, self.listLayout = _makeScrollArea(self)
        self.emptyWidget = EmptyStatusWidget(
            FluentIcon.FOLDER_ADD,
            self.tr("打开 .ef2 文件、拖入文件，或粘贴 .ef2 / ef2:// 文本开始导入"),
            self,
        )

        self.footerCard = SimpleCardWidget(self)
        self.folderLabel = BodyLabel(self.tr("保存目录"), self.footerCard)
        self.folderPicker = FolderPicker(lambda: cfg.downloadFolder.value, self.tr("默认"), self.footerCard)
        self.modeCombo = ComboBox(self.footerCard)
        self.autoStartCheck = CheckBox(self.tr("立即开始下载"), self.footerCard)
        self.progressBar = IndeterminateProgressBar(self.footerCard)
        self.importButton = PrimaryPushButton(FluentIcon.DOWNLOAD, self.tr("导入选中任务"), self.footerCard)

        self._initWidget()
        self._initLayout()
        self._bind()
        self._refreshState()

    def _initWidget(self) -> None:
        self.setAcceptDrops(True)
        self.countLabel.setTextColor(*SECONDARY_COLORS)
        self.folderPicker.setPath(str(currentOutputFolder()))
        self.modeCombo.addItems([
            self.tr("拆分为独立任务（推荐）"),
            self.tr("合并为单个批量任务"),
        ])
        self.modeCombo.setMinimumWidth(200)
        self.autoStartCheck.setChecked(True)
        self.progressBar.hide()
        self.emptyWidget.setMinimumWidth(260)

    def _initLayout(self) -> None:
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        toolbar.addWidget(self.openFileButton)
        toolbar.addWidget(self.pasteButton)
        toolbar.addWidget(self.clearButton)
        toolbar.addStretch(1)
        toolbar.addWidget(self.countLabel)
        toolbar.addSpacing(8)
        toolbar.addWidget(self.selectAllButton)
        toolbar.addWidget(self.invertButton)

        optionsRow = QHBoxLayout()
        optionsRow.setSpacing(12)
        optionsRow.addWidget(self.folderLabel)
        optionsRow.addWidget(self.folderPicker, 1)
        optionsRow.addWidget(self.modeCombo)
        optionsRow.addWidget(self.autoStartCheck)
        optionsRow.addWidget(self.importButton)

        footerLayout = QVBoxLayout(self.footerCard)
        footerLayout.setContentsMargins(16, 12, 16, 12)
        footerLayout.setSpacing(8)
        footerLayout.addLayout(optionsRow)
        footerLayout.addWidget(self.progressBar)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        root.addLayout(toolbar)
        root.addWidget(self.scrollArea, 1)
        root.addWidget(self.emptyWidget, 1, Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.footerCard)

    def _bind(self) -> None:
        self.openFileButton.clicked.connect(self._onOpenFilesClicked)
        self.pasteButton.clicked.connect(self._onPasteClicked)
        self.clearButton.clicked.connect(self._onClearClicked)
        self.selectAllButton.clicked.connect(self._onSelectAllClicked)
        self.invertButton.clicked.connect(self._onInvertClicked)
        self.importButton.clicked.connect(self._onImportClicked)

    def setSearchText(self, text: str) -> None:
        self._searchText = text.strip().lower()
        self._applyFilter()

    def loadEntries(self, entries: list[Ef2Entry], *, sourceTitle: str, sourceUrl: str) -> None:
        self._sourceTitle = sourceTitle or "ef2_batch"
        self._sourceUrl = sourceUrl or "ef2://import"
        _clearCards(self.listLayout, self._cards)
        for index, entry in enumerate(entries):
            card = ImportEntryCard(index, entry, self.scrollContainer)
            card.toggled.connect(lambda _checked: self._refreshState())
            self.listLayout.insertWidget(self.listLayout.count() - 1, card)
            self._cards.append(card)
        self._applyFilter()
        self._refreshState()

    def _applyFilter(self) -> None:
        for card in self._cards:
            card.setVisible(not self._searchText or self._searchText in card.searchKey)
        self._refreshState()

    def _visibleCards(self) -> list[ImportEntryCard]:
        return [card for card in self._cards if not card.isHidden()]

    def _selectedEntries(self) -> list[Ef2Entry]:
        return [card.entry for card in self._cards if card.isChecked()]

    def _refreshState(self) -> None:
        hasCards = bool(self._cards)
        visibleCount = len(self._visibleCards())
        selectedCount = len(self._selectedEntries())

        self.scrollArea.setVisible(hasCards and visibleCount > 0)
        self.emptyWidget.setVisible(not hasCards or visibleCount == 0)
        if hasCards and visibleCount == 0:
            self.emptyWidget.setText(self.tr("没有匹配的 EF2 条目"))
        else:
            self.emptyWidget.setText(self.tr("打开 .ef2 文件、拖入文件，或粘贴 .ef2 / ef2:// 文本开始导入"))
        self.emptyWidget.adjustSize()

        if hasCards:
            self.countLabel.setText(self.tr("已选 {0} / 共 {1} 条").format(selectedCount, len(self._cards)))
        else:
            self.countLabel.setText(self.tr("未加载条目"))

        self.clearButton.setEnabled(hasCards and not self._isImporting)
        self.selectAllButton.setEnabled(visibleCount > 0 and not self._isImporting)
        self.invertButton.setEnabled(visibleCount > 0 and not self._isImporting)
        self.openFileButton.setEnabled(not self._isImporting)
        self.pasteButton.setEnabled(not self._isImporting)
        self.importButton.setEnabled(selectedCount > 0 and not self._isImporting)
        self.progressBar.setVisible(self._isImporting)

    def _loadPaths(self, paths: list[Path]) -> None:
        allEntries: list[Ef2Entry] = []
        failedFiles: list[str] = []
        for path in paths:
            try:
                parsed = parseEf2Bytes(path.read_bytes())
                allEntries.extend(parsed)
            except OSError:
                failedFiles.append(path.name)

        if not allEntries:
            InfoBar.warning(
                self.tr("未解析到下载链接"),
                self.tr("所选文件中没有有效的 IDM .ef2 记录"),
                duration=3500,
                position=InfoBarPosition.BOTTOM_RIGHT,
                parent=self.window(),
            )
            return

        title = paths[0].stem if len(paths) == 1 else f"{paths[0].stem}_等{len(paths)}个文件"
        self.loadEntries(allEntries, sourceTitle=title, sourceUrl=str(paths[0].resolve()))
        detail = self.tr("已加载 {0} 条链接").format(len(allEntries))
        if failedFiles:
            detail += self.tr("（{0} 个文件读取失败）").format(len(failedFiles))
        InfoBar.success(
            self.tr("解析成功"),
            detail,
            duration=3000,
            position=InfoBarPosition.BOTTOM_RIGHT,
            parent=self.window(),
        )

    def _onOpenFilesClicked(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self.window(),
            self.tr("选择 IDM (.ef2) 文件"),
            "",
            self.tr("IDM 批量下载文件 (*.ef2);;所有文件 (*)"),
        )
        if paths:
            self._loadPaths([Path(p) for p in paths])

    def _onPasteClicked(self) -> None:
        text = QApplication.clipboard().text()
        entries = parseEf2Input(text)
        if not entries:
            InfoBar.warning(
                self.tr("剪贴板中没有有效内容"),
                self.tr("请复制 IDM .ef2 块文本或 ef2:// 协议链接后再试"),
                duration=3500,
                position=InfoBarPosition.BOTTOM_RIGHT,
                parent=self.window(),
            )
            return
        self.loadEntries(entries, sourceTitle="ef2_clipboard", sourceUrl="ef2://clipboard")
        InfoBar.success(
            self.tr("已从剪贴板解析"),
            self.tr("共识别 {0} 条下载链接").format(len(entries)),
            duration=2500,
            position=InfoBarPosition.BOTTOM_RIGHT,
            parent=self.window(),
        )

    def _onClearClicked(self) -> None:
        _clearCards(self.listLayout, self._cards)
        self._refreshState()

    def _onSelectAllClicked(self) -> None:
        for card in self._visibleCards():
            card.setChecked(True)
        self._refreshState()

    def _onInvertClicked(self) -> None:
        for card in self._visibleCards():
            card.setChecked(not card.isChecked())
        self._refreshState()

    def _addCreatedTask(self, task: Task, *, autoStart: bool) -> None:
        if self._taskService is not None:
            self._taskService.add(task, autoStart=autoStart)
        else:
            self._pack.addTask(task)

    def _onImportClicked(self) -> None:
        entries = self._selectedEntries()
        if not entries or self._isImporting:
            return

        folderText = self.folderPicker.path()
        outputFolder = Path(folderText) if folderText else currentOutputFolder()
        isBatchMode = self.modeCombo.currentIndex() == 1
        autoStart = self.autoStartCheck.isChecked()
        baseOptions = TaskOptions(
            url=self._sourceUrl,
            outputFolder=outputFolder,
            headers=currentHeaders(),
            subworkerCount=cfg.preBlockNum.value,
        )

        self._isImporting = True
        self._refreshState()

        if isBatchMode and len(entries) > 1:
            coro = self._buildMergedImport(entries, baseOptions)
        else:
            coro = self._buildSplitImport(entries, baseOptions)

        self._pack.submit(
            coro,
            done=lambda result: self._onImportFinished(result, outputFolder, autoStart),
            failed=self._onImportFailed,
            owner=self,
        )

    async def _buildMergedImport(
        self,
        entries: list[Ef2Entry],
        baseOptions: TaskOptions,
    ) -> tuple[list[Task], list[tuple[str, Exception]]]:
        task = await buildBatchTaskFromEntries(
            entries,
            batchName=self._sourceTitle,
            sourceUrl=self._sourceUrl,
            options=baseOptions,
            sourceFormat="ef2_page",
        )
        return [task], []

    async def _buildSplitImport(
        self,
        entries: list[Ef2Entry],
        baseOptions: TaskOptions,
    ) -> tuple[list[Task], list[tuple[str, Exception]]]:
        semaphore = asyncio.Semaphore(max(1, ef2Config.probeConcurrency.value))
        tasks: list[Task | None] = [None] * len(entries)
        errors: list[tuple[str, Exception]] = []

        async def buildOne(idx: int, entry: Ef2Entry) -> None:
            async with semaphore:
                try:
                    tasks[idx] = await buildTaskForSingleEntry(self._pack, entry, baseOptions)
                except Exception as e:
                    errors.append((entry.url, e))

        await asyncio.gather(*(buildOne(i, entry) for i, entry in enumerate(entries)))
        return [t for t in tasks if t is not None], errors

    def _onImportFinished(
        self,
        result: tuple[list[Task], list[tuple[str, Exception]]],
        outputFolder: Path,
        autoStart: bool,
    ) -> None:
        self._isImporting = False
        tasks, errors = result
        added = 0
        for task in tasks:
            try:
                self._addCreatedTask(task, autoStart=autoStart)
                added += 1
            except TaskError as e:
                errors.append((task.url, e))

        if added:
            saveLastOutputFolder(outputFolder)
            addRecentFolder(str(outputFolder))

        self._refreshState()
        if added and not errors:
            InfoBar.success(
                self.tr("导入完成"),
                self.tr("已成功添加 {0} 个下载任务").format(added),
                duration=3500,
                position=InfoBarPosition.BOTTOM_RIGHT,
                parent=self.window(),
            )
        elif added and errors:
            InfoBar.warning(
                self.tr("部分条目导入完成"),
                self.tr("成功添加 {0} 个任务，{1} 条失败").format(added, len(errors)),
                duration=5000,
                position=InfoBarPosition.BOTTOM_RIGHT,
                parent=self.window(),
            )
        else:
            firstReason = toLocalizedError(toTaskError(errors[0][1])) if errors else self.tr("未能创建任务")
            InfoBar.error(
                self.tr("导入失败"),
                firstReason,
                duration=5000,
                position=InfoBarPosition.BOTTOM_RIGHT,
                parent=self.window(),
            )

    def _onImportFailed(self, error: Exception) -> None:
        self._isImporting = False
        self._refreshState()
        InfoBar.error(
            self.tr("导入失败"),
            toLocalizedError(toTaskError(error)),
            duration=5000,
            position=InfoBarPosition.BOTTOM_RIGHT,
            parent=self.window(),
        )

    def dragEnterEvent(self, event) -> None:
        mime = event.mimeData()
        if mime.hasUrls() and any(resolveLocalEf2Path(u.toString()) is not None for u in mime.urls()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        mime = event.mimeData()
        paths = [
            path
            for u in mime.urls()
            if (path := resolveLocalEf2Path(u.toString())) is not None
        ]
        if paths:
            self._loadPaths(paths)
            event.acceptProposedAction()
            return
        super().dropEvent(event)


class ExportTab(QWidget):
    def __init__(self, taskService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._taskService = taskService
        self._cards: list[ExportTaskCard] = []
        self._searchText = ""
        self._excludedCount = 0

        self._refreshTimer = QTimer(self, singleShot=True)
        self._refreshTimer.setInterval(120)
        self._refreshTimer.timeout.connect(self.reloadTasks)

        self.statusFilter = ComboBox(self)
        self.onlySelectedFilesCheck = CheckBox(self.tr("仅导出已勾选子文件"), self)
        self.refreshButton = PushButton(FluentIcon.SYNC, self.tr("刷新"), self)
        self.selectAllButton = PushButton(self.tr("全选"), self)
        self.invertButton = PushButton(self.tr("反选"), self)
        self.clearSelectionButton = PushButton(self.tr("全不选"), self)

        self.scrollArea, self.scrollContainer, self.listLayout = _makeScrollArea(self)
        self.emptyWidget = EmptyStatusWidget(
            FluentIcon.SHARE,
            self.tr("当前没有可导出为 EF2 的下载任务"),
            self,
        )

        self.footerCard = SimpleCardWidget(self)
        self.summaryLabel = CaptionLabel("", self.footerCard)
        self.exportFileButton = PrimaryPushButton(FluentIcon.SAVE, self.tr("导出为 .ef2 文件"), self.footerCard)
        self.copyTextButton = PushButton(FluentIcon.COPY, self.tr("复制 .ef2 文本"), self.footerCard)
        self.copyUriButton = PushButton(FluentIcon.LINK, self.tr("复制 ef2:// 链接"), self.footerCard)

        self._initWidget()
        self._initLayout()
        self._bind()
        self.reloadTasks()

    def _initWidget(self) -> None:
        self.statusFilter.addItems([
            self.tr("全部任务"),
            self.tr("活动任务"),
            self.tr("已完成"),
            self.tr("失败"),
        ])
        self.statusFilter.setMinimumWidth(130)
        self.onlySelectedFilesCheck.setChecked(True)
        self.summaryLabel.setTextColor(*SECONDARY_COLORS)
        self.emptyWidget.setMinimumWidth(260)

    def _initLayout(self) -> None:
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        toolbar.addWidget(self.statusFilter)
        toolbar.addWidget(self.onlySelectedFilesCheck)
        toolbar.addWidget(self.refreshButton)
        toolbar.addStretch(1)
        toolbar.addWidget(self.selectAllButton)
        toolbar.addWidget(self.invertButton)
        toolbar.addWidget(self.clearSelectionButton)

        footerLayout = QHBoxLayout(self.footerCard)
        footerLayout.setContentsMargins(16, 12, 16, 12)
        footerLayout.setSpacing(8)
        footerLayout.addWidget(self.summaryLabel, 1)
        footerLayout.addWidget(self.copyUriButton)
        footerLayout.addWidget(self.copyTextButton)
        footerLayout.addWidget(self.exportFileButton)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        root.addLayout(toolbar)
        root.addWidget(self.scrollArea, 1)
        root.addWidget(self.emptyWidget, 1, Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.footerCard)

    def _bind(self) -> None:
        self.statusFilter.currentIndexChanged.connect(lambda _idx: self.reloadTasks())
        self.onlySelectedFilesCheck.toggled.connect(lambda _checked: self.reloadTasks())
        self.refreshButton.clicked.connect(self.reloadTasks)
        self.selectAllButton.clicked.connect(self._onSelectAll)
        self.invertButton.clicked.connect(self._onInvert)
        self.clearSelectionButton.clicked.connect(self._onClearSelection)
        self.exportFileButton.clicked.connect(self._onExportFileClicked)
        self.copyTextButton.clicked.connect(self._onCopyTextClicked)
        self.copyUriButton.clicked.connect(self._onCopyUriClicked)

        if self._taskService is not None:
            for sigName in ("taskAdded", "taskRemoved", "taskStarted", "taskPaused", "taskCompleted", "taskFailed"):
                sig = getattr(self._taskService, sigName, None)
                if sig is not None:
                    sig.connect(self._scheduleReload, owner=self)

    def _scheduleReload(self, *_args) -> None:
        self._refreshTimer.start()

    def setSearchText(self, text: str) -> None:
        self._searchText = text.strip().lower()
        self._applyFilter()

    def _matchesStatus(self, task: Task) -> bool:
        mode = self.statusFilter.currentIndex()
        if mode == 1:
            return task.status in {TaskStatus.RUNNING, TaskStatus.WAITING, TaskStatus.PAUSED}
        if mode == 2:
            return task.status == TaskStatus.COMPLETED
        if mode == 3:
            return task.status == TaskStatus.FAILED
        return True

    def reloadTasks(self) -> None:
        previouslyChecked = {card.task.taskId for card in self._cards if card.isChecked()}
        hadExisting = bool(self._cards)
        _clearCards(self.listLayout, self._cards)
        self._excludedCount = 0

        if self._taskService is None:
            self._refreshState()
            return

        onlySelected = self.onlySelectedFilesCheck.isChecked()
        tasks = sorted(self._taskService.tasks, key=lambda t: t.createdAt, reverse=True)
        for task in tasks:
            if not self._matchesStatus(task):
                continue
            entries = extractEntriesFromTask(task, onlySelected=onlySelected)
            if not entries:
                self._excludedCount += 1
                continue
            card = ExportTaskCard(task, entries, self.scrollContainer)
            if hadExisting:
                card.setChecked(task.taskId in previouslyChecked)
            card.toggled.connect(lambda _checked: self._refreshState())
            self.listLayout.insertWidget(self.listLayout.count() - 1, card)
            self._cards.append(card)

        self._applyFilter()

    def _applyFilter(self) -> None:
        for card in self._cards:
            card.setVisible(not self._searchText or self._searchText in card.searchKey)
        self._refreshState()

    def _visibleCards(self) -> list[ExportTaskCard]:
        return [card for card in self._cards if not card.isHidden()]

    def _selectedCards(self) -> list[ExportTaskCard]:
        return [card for card in self._cards if card.isChecked()]

    def _refreshState(self) -> None:
        hasCards = bool(self._cards)
        visibleCount = len(self._visibleCards())
        selectedCards = self._selectedCards()
        selectedTasks = len(selectedCards)
        selectedEntries = sum(len(card.entries) for card in selectedCards)

        self.scrollArea.setVisible(hasCards and visibleCount > 0)
        self.emptyWidget.setVisible(not hasCards or visibleCount == 0)
        if self._taskService is None:
            self.emptyWidget.setText(self.tr("无法连接到 Ghost Downloader 任务服务"))
        elif hasCards and visibleCount == 0:
            self.emptyWidget.setText(self.tr("没有匹配筛选条件的任务"))
        else:
            self.emptyWidget.setText(self.tr("当前没有可导出为 EF2 的下载任务"))
        self.emptyWidget.adjustSize()

        encodingLabel = ef2Config.exportEncoding.value.upper()
        summary = self.tr("已选 {0} 个任务（共 {1} 条链接） · 编码 {2}").format(
            selectedTasks, selectedEntries, encodingLabel,
        )
        if self._excludedCount:
            summary += self.tr(" · 已自动忽略 {0} 个非 HTTP/FTP 任务").format(self._excludedCount)
        self.summaryLabel.setText(summary)

        hasSelection = selectedEntries > 0
        self.selectAllButton.setEnabled(visibleCount > 0)
        self.invertButton.setEnabled(visibleCount > 0)
        self.clearSelectionButton.setEnabled(visibleCount > 0)
        self.exportFileButton.setEnabled(hasSelection)
        self.copyTextButton.setEnabled(hasSelection)
        self.copyUriButton.setEnabled(hasSelection)

    def _onSelectAll(self) -> None:
        for card in self._visibleCards():
            card.setChecked(True)
        self._refreshState()

    def _onInvert(self) -> None:
        for card in self._visibleCards():
            card.setChecked(not card.isChecked())
        self._refreshState()

    def _onClearSelection(self) -> None:
        for card in self._visibleCards():
            card.setChecked(False)
        self._refreshState()

    def _selectedTasks(self) -> list[Task]:
        return [card.task for card in self._selectedCards()]

    def _onExportFileClicked(self) -> None:
        tasks = self._selectedTasks()
        if not tasks:
            return
        defaultStem = Path(tasks[0].name).stem if len(tasks) == 1 else "ghost_downloader_tasks"
        defaultPath = str(currentOutputFolder() / f"{defaultStem}.ef2")
        target, _ = QFileDialog.getSaveFileName(
            self.window(),
            self.tr("导出为 IDM (.ef2) 文件"),
            defaultPath,
            self.tr("IDM 批量下载文件 (*.ef2);;所有文件 (*)"),
        )
        if not target:
            return
        if not target.lower().endswith(".ef2"):
            target = f"{target}.ef2"

        try:
            count, _ = exportTasksToEf2File(
                tasks,
                target,
                encoding=ef2Config.exportEncoding.value,
                onlySelected=self.onlySelectedFilesCheck.isChecked(),
                includeExtraHeaders=ef2Config.includeExtraHeaders.value,
                includeFilename=ef2Config.includeFilenameOnExport.value,
            )
        except OSError as e:
            InfoBar.error(
                self.tr("导出失败"),
                str(e),
                duration=4000,
                position=InfoBarPosition.BOTTOM_RIGHT,
                parent=self.window(),
            )
            return

        bar = InfoBar(
            icon=InfoBarIcon.SUCCESS,
            title=self.tr("导出成功"),
            content=self.tr("已导出 {0} 条链接到 {1}").format(count, Path(target).name),
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            duration=5000,
            position=InfoBarPosition.BOTTOM_RIGHT,
            parent=self.window(),
        )
        openBtn = PushButton(FluentIcon.FOLDER, self.tr("打开目录"), bar)
        openBtn.clicked.connect(lambda: revealInFolder(target))
        bar.addWidget(openBtn)
        bar.show()

    def _onCopyTextClicked(self) -> None:
        tasks = self._selectedTasks()
        if not tasks:
            return
        text, count, _ = exportTasksToEf2Text(
            tasks,
            onlySelected=self.onlySelectedFilesCheck.isChecked(),
            includeExtraHeaders=ef2Config.includeExtraHeaders.value,
            includeFilename=ef2Config.includeFilenameOnExport.value,
        )
        if not text:
            return
        _copyToClipboard(text)
        InfoBar.success(
            self.tr("已复制 .ef2 文本"),
            self.tr("已复制 {0} 条下载记录到剪贴板").format(count),
            duration=2500,
            position=InfoBarPosition.BOTTOM_RIGHT,
            parent=self.window(),
        )

    def _onCopyUriClicked(self) -> None:
        tasks = self._selectedTasks()
        if not tasks:
            return
        uris, _ = exportTasksToEf2Uris(
            tasks,
            onlySelected=self.onlySelectedFilesCheck.isChecked(),
            includeExtraHeaders=ef2Config.includeExtraHeaders.value,
            includeFilename=True,
        )
        if not uris:
            return
        _copyToClipboard("\n".join(uris))
        InfoBar.success(
            self.tr("已复制 ef2:// 链接"),
            self.tr("已复制 {0} 条 ef2:// 协议链接到剪贴板").format(len(uris)),
            duration=2500,
            position=InfoBarPosition.BOTTOM_RIGHT,
            parent=self.window(),
        )


class Ef2Page(PackPage, QWidget):
    icon = Ef2NavIcon()
    title = N("PackPage", "IDM EF2")

    def __init__(self, pack: Ef2Pack, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pack = pack
        self._taskService = _resolveTaskService(pack, parent)
        self._searchText = ""

        self.tabBar = SegmentedWidget(self)
        self.stackedWidget = QStackedWidget(self)
        self.importTab = ImportTab(pack, self._taskService, self.stackedWidget)
        self.exportTab = ExportTab(self._taskService, self.stackedWidget)

        self._initWidget()
        self._initLayout()
        self._bind()

    def _initWidget(self) -> None:
        self.setObjectName("Ef2Page")
        self.stackedWidget.addWidget(self.importTab)
        self.stackedWidget.addWidget(self.exportTab)
        for key, text, icon in (
            ("import", self.tr("导入 .ef2 / ef2://"), FluentIcon.DOWNLOAD),
            ("export", self.tr("导出任务为 .ef2"), FluentIcon.SHARE),
        ):
            self.tabBar.addItem(
                key,
                text,
                onClick=lambda _=False, k=key: self._onTabChanged(k),
                icon=icon,
            )
        # SegmentedItem defaults to vertical Fixed; align mixed CJK/ASCII heights cleanly.
        for item in self.tabBar.items.values():
            item.setSizePolicy(item.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Expanding)
        self.tabBar.setCurrentItem("import")
        self.stackedWidget.setCurrentWidget(self.importTab)

    def _initLayout(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        layout.setSpacing(12)
        layout.addWidget(self.tabBar, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.stackedWidget, 1)

    def _bind(self) -> None:
        pass

    def _onTabChanged(self, routeKey: str) -> None:
        if routeKey == "export":
            self.stackedWidget.setCurrentWidget(self.exportTab)
            self.exportTab.reloadTasks()
        else:
            self.stackedWidget.setCurrentWidget(self.importTab)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.stackedWidget.currentWidget() is self.exportTab:
            self.exportTab.reloadTasks()

    @property
    def searchPlaceholder(self) -> str:
        return self.tr("搜索 EF2 条目或下载任务")

    def setSearchText(self, text: str) -> None:
        self._searchText = text
        self.importTab.setSearchText(text)
        self.exportTab.setSearchText(text)
