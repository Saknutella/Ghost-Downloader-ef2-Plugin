<div align="center">

<img src="assets/icon.png" width="96" alt="IDM EF2 Pack" />

<h1>IDM EF2 导入导出（<code>ef2_pack</code>）</h1>

<p>面向 <strong>Ghost Downloader 3</strong> 的社区功能包：完整支持 <strong>IDM (<code>.ef2</code>) 批量下载文件</strong> 与 <strong><code>ef2://</code> 协议链接</strong> 的导入与导出。</p>

</div>

> [!NOTE]
> 需要 **Ghost Downloader 3 v4.7.0** 及以上桌面端版本（Windows / macOS / Linux），依赖官方内置的 `http_pack`。

## 功能特性

- **多入口导入 `.ef2` 文件**
  - **新建任务 -> 导入文件**：原生出现在文件选择器的 `IDM 批量下载文件 (*.ef2)` 过滤器中。
  - **全局拖放 / 双击关联**：直接把 `.ef2` 拖进主窗口，或在「设置 -> 文件与协议关联」中开启 `.ef2` 文件关联后双击打开。
  - **在线 `.ef2` 链接**：自动识别指向 `.ef2` 的 HTTP/HTTPS 链接并解析（可在设置中关闭）。
  - **单条 / 批量智能适配**：单条目自动转为原生 `HttpTask` / `FtpTask`；多条目生成带**文件勾选树**的多文件批量任务，也可在侧边栏工作台选择「拆分为独立任务」逐条导入。
- **支持 `ef2://` 协议链接**
  - 兼容 [MotooriKashin/ef2](https://github.com/MotooriKashin/ef2) 的 `ef2://<base64>` 协议（`-u` / `-r` / `-a` / `-c` / `-o` / `-s` / `-d` / `-U` / `-P` / `-H`）及 Base64 封装的 `< ... >` 块文本。
  - 支持剪贴板自动监听（可在「设置 -> 剪贴板监听」中开关）及系统 `ef2://` 协议关联。
- **任务导出为 `.ef2` / `ef2://`**
  - 侧边栏新增 **IDM EF2** 工作台，支持按状态筛选、搜索、多选 Ghost Downloader 中的下载任务，一键导出为标准 CRLF `.ef2` 文件、复制 `.ef2` 文本或复制 `ef2://` 协议链接。
  - 自动提取 HTTP/HTTPS/FTP 任务的直链、`Cookie`、`Referer`、`User-Agent`、HTTP Basic Auth（自动还原 `username:` / `password:`）以及自定义请求标头，并自动过滤 Ghost Downloader 内部默认噪声标头。
  - 批量任务的右键菜单与任务详情抽屉内也提供一键导出入口。
- **完整编码与方言兼容**
  - 解析兼容 UTF-8（含/不含 BOM）、UTF-16、GB18030 / CP1252，兼容 GoFile Enhanced、Bilibili-Evolved、IDM 原生导出的各类 `< ... >` 变体。
  - 导出支持选择 `UTF-8`、`UTF-8 with BOM`、`GB18030`（适配老版本中文 Windows IDM）。

## 支持的 `.ef2` 文件格式示例

```text
<
https://store1.gofile.io/download/web/xxxx/file1.zip
cookie: accountToken=xxxxxxxx
referer: https://gofile.io/
User-Agent: Mozilla/5.0
>
<
https://example.com/archive/part2.7z
username: demo
password: secret
description: Part 2
>
```

## 安装方式

### 方式一：通过功能市场安装（推荐）

在 Ghost Downloader 左侧导航栏打开 **功能市场**，搜索 `IDM EF2 导入导出`（`ef2_pack`）点击安装，重启客户端后生效。

### 方式二：通过本地 ZIP 安装

1. 从 Releases 下载最新的 `ef2_pack-<version>.zip`（或在本地运行 `python scripts/build_pack.py` 打包）。
2. 在 Ghost Downloader 的 **功能市场 -> 已安装 -> 从本地安装** 中选择该 `.zip` 文件，重启生效。

### 方式三：开发调试手动放置

将本仓库中的 `ef2_pack/` 文件夹复制到 Ghost Downloader 数据目录的 `features/ef2_pack/`（或开发环境的 `features/ef2_pack/`）下重启即可加载。

## 开发与打包

```bash
# 运行全部单元测试
python -m unittest discover -s tests -v

# 构建符合 Ghost Downloader Market 规范的 Release ZIP
python scripts/build_pack.py
```

### 提交到 Ghost Downloader Market

1. 推送版本 Tag（如 `git tag v1.0.0 && git push --tags`），GitHub Actions 会自动测试、打包并发布 `ef2_pack-1.0.0.zip` 到 Release。
2. 将 [market/ef2_pack.toml](market/ef2_pack.toml) 提交 PR 到 [XiaoYouChR/Ghost-Downloader-Market](https://github.com/XiaoYouChR/Ghost-Downloader-Market) 的 `packs/ef2_pack.toml` 即可上架并自动同步后续版本。

## 免责声明与商标说明

- 本项目为独立开发的社区功能包，与 **Tonec Inc.**（**Internet Download Manager / IDM** 商标持有者）及 **Ghost Downloader** 官方团队均无隶属或背书关系；文中提及 IDM 及 `.ef2` 仅用于说明文件格式与协议兼容性。
- 本功能包仅提供本地 `.ef2` 文件及 `ef2://` 链接的格式解析与导出能力，不包含任何破解或绕过鉴权功能。请确保你在导出、导入或使用包含 Cookie 与认证信息的下载任务时遵守目标网站的服务条款及相关法律法规。

## 许可证

本项目基于 [GNU General Public License v3.0 (GPL v3.0)](LICENSE) 许可证开源分发。

Copyright © 2026 Saknutella.
