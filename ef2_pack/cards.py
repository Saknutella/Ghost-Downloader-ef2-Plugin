from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication, QFileDialog, QHBoxLayout, QWidget
from qfluentwidgets import Action, FluentIcon, InfoBar, InfoBarIcon, InfoBarPosition, PushButton, RoundMenu

from app.platform.desktop import revealInFolder
from app.view.cards.draft_cards import MultiFileDraftCard
from app.view.cards.task_cards import MultiFileTaskCard
from app.view.dialogs.file_select import FileSelectDialog
from app.view.dialogs.task_drawer import DetailCard, InfoRow

from .config import ef2Config
from .exporter import exportTasksToEf2File, exportTasksToEf2Text


def exportSingleTaskWithDialog(task, parent: QWidget | None) -> None:
    defaultName = f"{Path(task.name).stem or 'downloads'}.ef2"
    target, _ = QFileDialog.getSaveFileName(
        parent,
        "导出为 IDM (.ef2) 文件",
        defaultName,
        "IDM 批量下载文件 (*.ef2);;所有文件 (*)",
    )
    if not target:
        return
    if not target.lower().endswith(".ef2"):
        target = f"{target}.ef2"

    try:
        count, _ = exportTasksToEf2File(
            [task],
            target,
            encoding=ef2Config.exportEncoding.value,
            includeExtraHeaders=ef2Config.includeExtraHeaders.value,
            includeFilename=ef2Config.includeFilenameOnExport.value,
        )
    except OSError as e:
        InfoBar.error(
            "导出失败",
            str(e),
            duration=4000,
            position=InfoBarPosition.BOTTOM_RIGHT,
            parent=parent,
        )
        return

    from PySide6.QtCore import Qt

    bar = InfoBar(
        icon=InfoBarIcon.SUCCESS,
        title="已导出 EF2 文件",
        content=f"共导出 {count} 条链接到 {Path(target).name}",
        orient=Qt.Orientation.Horizontal,
        isClosable=True,
        duration=5000,
        position=InfoBarPosition.BOTTOM_RIGHT,
        parent=parent,
    )
    openBtn = PushButton(FluentIcon.FOLDER, "打开目录", bar)
    openBtn.clicked.connect(lambda: revealInFolder(target))
    bar.addWidget(openBtn)
    bar.show()


class Ef2DraftCard(MultiFileDraftCard):
    fileSelectDialog = FileSelectDialog


class Ef2TaskCard(MultiFileTaskCard):
    fileSelectDialog = FileSelectDialog

    def createContextMenu(self) -> RoundMenu:
        menu = super().createContextMenu()
        menu.addSeparator()
        exportAction = Action(FluentIcon.SHARE, self.tr("导出为 IDM (.ef2) 文件..."), self)
        exportAction.triggered.connect(lambda: exportSingleTaskWithDialog(self._task, self.window()))
        menu.addAction(exportAction)
        return menu


class Ef2DetailCard(DetailCard):
    def __init__(self, task, parent: QWidget | None = None):
        super().__init__(self.tr("IDM EF2 批次信息"), parent)
        self._task = task
        self.countRow = InfoRow(self.tr("条目数量"), self.card)
        self.headersRow = InfoRow(self.tr("标头摘要"), self.card)
        self.exportButton = PushButton(FluentIcon.SHARE, self.tr("导出为 .ef2"), self.card)
        self.copyButton = PushButton(FluentIcon.COPY, self.tr("复制 .ef2 文本"), self.card)
        self._initLayout()
        self._bind()
        self.refresh()

    def _initLayout(self) -> None:
        self.bodyLayout.addWidget(self.countRow)
        self.bodyLayout.addWidget(self.headersRow)

        actionRow = QHBoxLayout()
        actionRow.setSpacing(8)
        actionRow.addWidget(self.exportButton)
        actionRow.addWidget(self.copyButton)
        actionRow.addStretch(1)
        self.bodyLayout.addLayout(actionRow)

    def _bind(self) -> None:
        self.exportButton.clicked.connect(lambda: exportSingleTaskWithDialog(self._task, self.window()))
        self.copyButton.clicked.connect(self._onCopyClicked)

    def refresh(self) -> None:
        files = self._task.files or []
        selected = sum(1 for f in files if f.selected)
        self.countRow.setValue(self.tr("已选 {0} / 共 {1} 条链接").format(selected, len(files)))

        cookieCount = sum(1 for f in files if any(k.lower() == "cookie" for k in getattr(f, "headers", {})))
        refererCount = sum(1 for f in files if any(k.lower() == "referer" for k in getattr(f, "headers", {})))
        uaCount = sum(1 for f in files if getattr(f, "userAgent", ""))
        parts: list[str] = []
        if cookieCount:
            parts.append(f"Cookie ×{cookieCount}")
        if refererCount:
            parts.append(f"Referer ×{refererCount}")
        if uaCount:
            parts.append(f"User-Agent ×{uaCount}")
        self.headersRow.setValue(" · ".join(parts) if parts else self.tr("无附加标头"))

    def _onCopyClicked(self) -> None:
        text, count, _ = exportTasksToEf2Text(
            [self._task],
            includeExtraHeaders=ef2Config.includeExtraHeaders.value,
            includeFilename=ef2Config.includeFilenameOnExport.value,
        )
        if not text:
            return
        app = QApplication.instance()
        if hasattr(app, "clipboardListener"):
            app.clipboardListener.setText(text)
        else:
            QApplication.clipboard().setText(text)
        InfoBar.success(
            self.tr("已复制"),
            self.tr("已复制 {0} 条 EF2 记录到剪贴板").format(count),
            duration=2500,
            position=InfoBarPosition.BOTTOM_RIGHT,
            parent=self.window(),
        )
