from __future__ import annotations

from typing import TYPE_CHECKING

from app.config.cfg import (
    BoolValidator,
    ConfigItem,
    OptionsConfigItem,
    OptionsValidator,
    RangeConfigItem,
    RangeValidator,
)
from app.models.pack import PackConfig

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget
    from app.view.components.setting_card_group import CollapsibleSettingCardGroup

EXPORT_ENCODINGS = ["utf-8", "utf-8-sig", "gb18030"]


class Ef2Config(PackConfig):
    associateFileTypes = ConfigItem("Ef2", "AssociateFileTypes", False, BoolValidator())
    associateUriSchemes = ConfigItem("Ef2", "AssociateUriSchemes", False, BoolValidator())
    shouldParseOnlineEf2 = ConfigItem("Ef2", "ParseOnlineEf2", True, BoolValidator())
    probeOnImport = ConfigItem("Ef2", "ProbeOnImport", True, BoolValidator())
    probeConcurrency = RangeConfigItem("Ef2", "ProbeConcurrency", 5, RangeValidator(1, 16))
    applyEf2OutputFolder = ConfigItem("Ef2", "ApplyEf2OutputFolder", False, BoolValidator())
    exportEncoding = OptionsConfigItem(
        "Ef2", "ExportEncoding", "utf-8", OptionsValidator(EXPORT_ENCODINGS),
    )
    includeExtraHeaders = ConfigItem("Ef2", "IncludeExtraHeaders", True, BoolValidator())
    includeFilenameOnExport = ConfigItem("Ef2", "IncludeFilenameOnExport", False, BoolValidator())

    def settingGroups(self, parent: QWidget) -> list[CollapsibleSettingCardGroup]:
        from qfluentwidgets import ComboBoxSettingCard, FluentIcon, RangeSettingCard, SwitchSettingCard
        from app.view.components.setting_card_group import CollapsibleSettingCardGroup

        group = CollapsibleSettingCardGroup(self.tr("IDM EF2 导入导出"), "ef2", parent)
        group.addSettingCards([
            SwitchSettingCard(
                FluentIcon.GLOBE,
                self.tr("解析在线 .ef2 链接"),
                self.tr("HTTP 链接指向 .ef2 文件时自动解析其中的下载列表，关闭时仅下载 .ef2 文件本身"),
                self.shouldParseOnlineEf2,
                group,
            ),
            SwitchSettingCard(
                FluentIcon.SEARCH,
                self.tr("导入时自动探测文件信息"),
                self.tr("批量导入 .ef2 时提前探测远程文件名、大小与分片支持；超大列表可关闭以加速导入"),
                self.probeOnImport,
                group,
            ),
            RangeSettingCard(
                self.probeConcurrency,
                FluentIcon.SPEED_HIGH,
                self.tr("批量探测并发数"),
                self.tr("导入包含多个链接的 .ef2 文件时，同时探测远程元数据的最大并发连接数"),
                group,
            ),
            SwitchSettingCard(
                FluentIcon.FOLDER,
                self.tr("应用 ef2:// 中的保存目录"),
                self.tr("解析 ef2:// 链接时使用其 -o 参数指定的目录，关闭时统一保存到当前下载目录"),
                self.applyEf2OutputFolder,
                group,
            ),
            ComboBoxSettingCard(
                self.exportEncoding,
                FluentIcon.DOCUMENT,
                self.tr("导出 .ef2 文件编码"),
                self.tr("UTF-8 通用性最佳；若需兼容老版本中文 Windows IDM 可选择 GB18030"),
                texts=[
                    self.tr("UTF-8（推荐）"),
                    self.tr("UTF-8 with BOM"),
                    self.tr("GB18030（兼容旧版中文 IDM）"),
                ],
                parent=group,
            ),
            SwitchSettingCard(
                FluentIcon.TAG,
                self.tr("导出时保留完整请求标头"),
                self.tr("除 Cookie 外同时导出 Referer、User-Agent 及自定义请求标头"),
                self.includeExtraHeaders,
                group,
            ),
            SwitchSettingCard(
                FluentIcon.EDIT,
                self.tr("导出时附带 filename 字段"),
                self.tr("写入扩展的 filename: 字段以保留任务文件名（部分严格原生 IDM 导入器会忽略该行）"),
                self.includeFilenameOnExport,
                group,
            ),
        ])
        return [group]


ef2Config = Ef2Config()
