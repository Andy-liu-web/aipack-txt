# AIPack v3.12 开源清洁版

AIPack 用于把项目文件夹、ZIP 或单文件转换成少量 TXT 分片，并支持校验和无损还原。

适合“AI 项目交接 / 国产模型上传 / 多文件转少量文本”的本地场景。

## 能做什么

- 项目文件夹 -> 少量 TXT -> 还原项目文件夹
- ZIP / 单文件 -> 少量 TXT -> 原样还原 ZIP / 文件字节
- 分片 SHA-256 和整体 SHA-256 校验
- 自动生成 AI 可读项目索引
- 自动生成独立还原工具
- 不联网，不调用模型

## 不能做什么

- 不是加密工具
- 不是压缩格式替代品
- 不是完整文件系统克隆工具
- 不承诺保存 ACL、所有者、ADS、symlink/hardlink 语义、访问时间等系统级元数据

拿到完整 TXT 分片的人，可以还原原始软件包。

## 图形界面

```bash
python aipack_gui.py
```

Windows 可双击：

```text
START_AIPACK_GUI.cmd
```

基本流程：

1. 选择项目文件夹、ZIP 或文件。
2. 点击“生成 TXT”。
3. 上传 / 分享 `01_UPLOAD_THESE_TXT_ONLY` 里的 TXT。
4. 用“检查 TXT”和“智能还原”完成校验和还原。

## 命令行

```bash
python aipack.py texts my_project --max-texts 3 --clean --force
python aipack.py check-texts my_project_AIPACK_TEXTS
python aipack.py restore-texts my_project_AIPACK_TEXTS --out restored_my_project --force
```

自测：

```bash
python aipack.py selftest --clean
```

## 建议容量

没有写死最大文件数量。TXT 分片默认 3 个，硬上限 200 个。

自用建议范围：1-3000 个文件，10-300MB。更大项目请先跑 `roundtrip` 验证。

## 许可证

MIT。
