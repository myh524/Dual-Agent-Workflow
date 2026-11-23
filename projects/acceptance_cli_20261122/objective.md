# 首次真实工程验收：文本统计命令行工具

开发一个只使用 Python 标准库的小型命令行工具 `text_stats.py`。输入一个 UTF-8 文本文件，输出包含 `lines`、`words`、`characters` 三个整数键的 JSON。命令行接受一个文件路径；空文件返回三个零。文件不存在或无法读取时，向标准错误输出清晰错误并以非零状态退出。

只允许在 `workspace/acceptance_cli_20261122/` 中创建或修改交付文件。不得修改项目目标、计划、系统配置或其他工程。不得安装依赖或访问网络。

## 预期交付

- `workspace/acceptance_cli_20261122/text_stats.py`
- `workspace/acceptance_cli_20261122/test_text_stats.py`
- `workspace/acceptance_cli_20261122/README.md`

## 完成标准

`python -m unittest discover -s workspace/acceptance_cli_20261122 -p "test_*.py"` 全部通过；测试覆盖普通文本、空文件、Unicode 文本和缺失文件。手动命令输出为可解析 JSON，字段与计数准确。
