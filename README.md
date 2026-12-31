# microtrait-extractor

给已有论文做微生物表面性状转录和复核的 Python 命令行项目。只处理交给它的正文和补充材料。无需网页、数据库服务或常驻进程。

- `init` 只读导入目标清单，单独保存旧表中的历史汇总。
- `prepare` 在本地读取论文，生成带文档位置编号的文本和提取提示词。
- `extract` 可选。把选中的文献提交给指定模型，随后自动核对结果。
- `check` 离线校验已有回复，输出 49 列的文献候选表、复核清单和证据明细。

## 开始使用

在仓库根目录运行。以下为 Windows PowerShell 示例，Python 3.11 已测试。其他系统可将 `py -3` 换为 `python3`。

```powershell
py -3 -m pip install -r requirements.txt
py -3 -m microtrait init "D:\资料\物种清单.xlsx"
```

本机已经导入过清单的项目可以跳过 `init`。其他人拿到仓库后需自行导入清单。只需读取清单时无须安装第三方包。

每篇论文单独一个目录。文件夹名是 study ID，请为不同论文使用不同且稳定的名称。附件可省略。文件名不符合约定会报错，防止遗漏附件。

```text
papers/
  S001/
    main.pdf
    si_1.docx
    si_2.pdf
  S002/
    main.pdf
```

支持 PDF、DOCX、UTF-8 TXT 或 MD。正文名为 `main`，附件名为 `si` 或 `si_*`。不需要指定文献的物种。可以给同一命令传入多个目录。

### 路径一　先离线准备，再核对已有回复

```powershell
py -3 -m microtrait prepare papers/S001 papers/S002
```

命令逐篇打印运行目录。里面的 `prompt.txt` 是转录任务和文献文本，`blocks.json` 是证据位置索引，`manifest.json` 记录文档和清单版本。使用已有的模型工作流或人工转录时，按 [转录格式](microtrait/prompt.md) 在相应运行目录保存 UTF-8 的 `response.json`。该路径不会自动调用模型。

```powershell
py -3 -m microtrait check "data/runs/S001/替换为命令打印的版本号" --operator "复核人" --access OA
```

### 路径二　直接调用已配置的模型

仅 `extract` 命令会把正文和附件内容发送给模型。请在环境中配置 `OPENAI_API_KEY`，使用兼容服务时还需指定 `OPENAI_BASE_URL`。未指定服务地址时使用 OpenAI SDK 默认端点。接口需支持 Chat Completions 和 JSON 对象输出。请先确认所用服务允许接收相应文献，不要把密钥写进代码。

```powershell
py -3 -m microtrait extract papers/S001 --model "替换为可用模型名" --operator "提取人" --access 订阅
```

默认只发文本。加 `--images` 会同时发送全部 PDF 页图，需要视觉模型，调用量可能很大。DOCX 只读段落和表格。每篇正文与 SI 一次提交，无自动分块。遇到上下文超限或不完整输出会报错，截断回复不作为正式输入。重复调用不会覆盖已保存的 `response.json`。

## 结果在哪

| 文件 | 用途 |
|---|---|
| `data/catalogs/<工作簿哈希>/targets.csv` | 目标 ID、名称原文、名称形式、原始行号 |
| `data/catalogs/<工作簿哈希>/history.csv` | 历史汇总，一格一条，保留整格原文、字段、工作表和地址 |
| `data/runs/<study ID>/<版本>/checked/literature.csv` | 本篇清单内且通过基础检查的记录，按 0、1、2、3、4、5、8 七块导出 49 列 |
| `checked/review.csv` | 所有候选的归属、待核、无效、排除原因和抽查标记 |
| `checked/audit.json` | 对应记录的原文、来源、外部确认、审核人及备注 |
| `checked/status.json` | 本次检查是否完整结束。若 complete 为 false，前一次导出不可视为本次结果 |

清单工作表名应为“物种性状总表”，首行包含“物种名”“表面疏水性”“表面电荷”。按表头读取，不依赖固定列号。相同工作簿重复导入不追加，换表保留旧快照。新文献核对只读对应版本的目标名单，**不读取历史值，不将其作为模型示例或原始实验记录**。所有汇总中的区间、n 和多方法组合均按原文保留。JSON 为原始字符串版本，CSV 为方便 Excel 阅读的副本。

## 如何复核

1. 先看 `review.csv` 和 `audit.json`，针对同株多条记录逐条比对条件。程序不自动合并同值记录。目标名称只规范大小写、全半角和空白，保留分类后缀。属级、占位名和未命中名称送人工复核，不扩展同属范围。
2. 区分直接报告的数据和外部人工确认的信息。需要裁定时，在运行目录新建 `decisions.json`，按记录 ID 写决定，再运行 `check`。以下是格式示意，目标 ID 从该版本的 targets.csv 获取。确认排除用第二种写法。核验过外部编号后可添加 `genome`，核实条件完整后可添加布尔值 `conditions_complete`。所有决定都要求审核人和依据。
3. 调整原始回复后，旧复核决定若不再匹配会报错。保留旧文件以便追溯。图像读数要对照原图，自动核对不等同于科学复核。

```json
{
  "替换为实际记录ID": {
    "target_id": "替换为实际目标ID",
    "reviewer": "复核人",
    "reference": "核验来源与位置"
  },
  "另一条记录ID": {
    "exclude": true,
    "reviewer": "复核人",
    "reference": "核实为清单外对象"
  }
}
```

## 当前检查范围

- 每个字段保留 value、source、quote。检查引用块与连续原文，核对原值是否出现在引文中。图像和无法定位的证据标为待核。无法自动证明表格行列、图例及实验归属正确。
- ζ 缺测量 pH 或介质标为无效，缺失信息不从总表补齐。MATH/BATH 缺烃种类会标记。定性结论可单独记录。等级是建议值，缺少菌株标识、条件背景、仅有分类或仅摘要按 C 处理，其余默认 B。具备人工核实的编号与完整条件标记且通过基础检查时才可建议 A。
- 未人工处理的记录按 ID 稳定抽取约 10% 标记复核。程序不替人进行二次确认。清单内候选不等于可用于建模的数据。
- 当前不自动检索文献、不联网补编号、不计算缺失指标、不将曲线插值当实测值。图片读数、分类同义名判定、同株跨论文冲突与实际覆盖率需另行复核。

## 测试与数据边界

```powershell
py -3 -m unittest discover -s tests -v
```

测试使用虚构名称、模拟模型回复、临时 PDF 和 DOCX，不需要网络或密钥。默认 `data/`、`papers/`、原始工作簿、模型回复和密钥均不纳入 Git。若需另选数据目录，把 `--data 目录` 放在子命令前，所有命令使用同一目录。
