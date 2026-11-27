# StoryCast 角色识别 LoRA 微调（QLoRA）

> 目标：用产品自有数据（已确认角色卡 + 故事页文本 + 教师修改闭环）构造「角色识别」
> 指令数据集，在**有 GPU 的机器**上用 QLoRA 微调一个开源 instruct 模型，通过 vLLM 以
> OpenAI 兼容接口接入 StoryCast，替代/补强通用模型的角色抽取。
>
> **本机（演示机）无 GPU，本轮不执行训练**：脚本、数据、评测协议全部就绪，
> `--dry-run` 已在本机跑通（校验数据 + 打印超参 + 显存建议）；真实训练/指标在 GPU 机器上按本文执行。

## 1. 文件与职责

| 文件 | 作用 |
|---|---|
| `backend/storycast/training/data.py` | 数据集构建：数据库样本 + 4 类长尾增强；输出 JSONL + `TrainingDatasetReport` |
| `backend/storycast/training/prepare_dataset.py` | CLI：`python -m storycast.training.prepare_dataset` |
| `backend/storycast/training/train_qlora.py` | QLoRA 训练脚本（PEFT + transformers + bitsandbytes，按需 import；`--dry-run` 无依赖可用） |
| `backend/storycast/training/evaluate.py` | 字符级 / 实体级 P-R-F1 + before/after 对比协议 |
| `backend/storycast/training/serve_vllm.py` | 打印 vLLM LoRA serving 命令与 StoryCast 环境变量，可选 `--check` 冒烟 |
| `backend/requirements-train.txt` | 训练/部署可选依赖（演示机不安装） |
| `backend/storycast/api/routes/training.py` | `POST /api/training/dataset`、`GET /api/training/dataset` |
| `docs/evaluation.md` | 指标口径、Langfuse 面板对照、阈值 |

## 2. 数据构建

### 2.1 数据来源

1. **数据库真实样本**（优先）：遍历书籍 → 取该书的角色卡（`prompt_status='confirmed'` 优先，
   没有确认卡时退回全部角色）→ 拼接该书所有页 `text`（无页文本时用 `synopsis/moral`）。
   一条样本 = 故事正文 → 角色 JSON（name / role / aliases / relation）。
2. **长尾增强**（每本书 4 条，确定性生成，`meta.long_tail` 标注）：

| 长尾类型 | 构造方式 | 训练目标 |
|---|---|---|
| `missing_character` | 把某个配角替换为「那个朋友」，标签只保留真实出场角色 | 学会不臆测未点名角色（降低漏角色/幻觉） |
| `merged_characters` | 两个角色替换成「小兔子一家」群像称谓，标签是合并实体 + 成员 aliases | 处理「角色合并」 |
| `alias_confusion` | 主角换成昵称「小宝」，标签保留规范名 + aliases | 处理别名归一 |
| `relation_confusion` | 文中用「家人/妈妈」等关系称谓指代，标签标注 relation | 处理关系与身份混淆 |

3. **空库回退**：数据库还没有绘本/角色时，使用内置合成样本（3 本书 × 5 条 = 15 条，
   含 12 条长尾），仅用于打通流程；报告 `notes` 会明确标注，训练前请先生成绘本并确认角色卡。

### 2.2 JSONL 格式

一行一个 case（`messages` 可直接喂 `trl.SFTTrainer`）：

```json
{
  "id": "lora_1a2b3c4d5e6f",
  "messages": [
    {"role": "system", "content": "你是幼儿绘本的教研助理……"},
    {"role": "user", "content": "从下面的故事文本中识别所有真实出场的角色……【故事文本】……"},
    {"role": "assistant", "content": "{\"characters\": [{\"aliases\": [], \"name\": \"小兔子\", \"relation\": \"\", \"role\": \"主角\"}], \"long_tail\": null}"}
  ],
  "meta": {"source": "database", "book_id": "bk_...", "long_tail": null, "labels": ["主角", "配角"], "notes": "……"}
}
```

- `assistant.content` 是 **JSON 字符串**（不是嵌套对象），便于 SFT 直接学习结构化输出。
- 训练/评测前用 `load_cases` / `--check` 校验结构。
- 输出默认路径：`<STORYCAST_DATA_DIR>/training/dataset.jsonl`；报告：`<...>/training/dataset_report.json`。
  输出路径必须位于 `STORYCAST_DATA_DIR` 内（接口会拒绝越界路径，返回 400）。

### 2.3 构建命令

```bash
cd backend

# 全部书籍
python -m storycast.training.prepare_dataset

# 单本书
python -m storycast.training.prepare_dataset --book-id bk_xxx

# 自定义输出 + 打印最近一次报告
python -m storycast.training.prepare_dataset --output training/dataset.jsonl --stats

# 只校验已有文件（不重建）
python -m storycast.training.prepare_dataset --check --output training/dataset.jsonl
```

API 等价入口：

```bash
curl -X POST http://127.0.0.1:8000/api/training/dataset -H "Content-Type: application/json" -d '{}'
curl http://127.0.0.1:8000/api/training/dataset
```

返回 `TrainingDatasetReport`：`{path, cases, long_tail_cases, labels, notes}`。

## 3. QLoRA 训练（GPU 机器）

### 3.1 环境

```bash
# 建议 Python 3.10+，先按显卡驱动安装对应 CUDA 版 torch，再装其余依赖
pip install -r backend/requirements-train.txt
nvidia-smi   # 确认可见 GPU
```

依赖：`torch` / `transformers` / `accelerate` / `datasets` / `peft` / `trl` / `bitsandbytes`（版本见 requirements-train.txt）。
演示机**未安装**这些依赖，`train_qlora.py` 采用按需 import，因此不影响离线运行与测试。

### 3.2 超参（默认值，已写入脚本 `DEFAULT_LORA`）

| 项 | 默认 | 说明 |
|---|---|---|
| base model | `Qwen/Qwen2.5-1.5B-Instruct` | 中文 instruct，1.5B 性价比高；可换 0.5B/7B |
| 量化 | 4-bit NF4 + double quant | QLoRA 标准配置，compute dtype bf16 |
| LoRA r / alpha / dropout | 16 / 32 / 0.05 | target modules：q,k,v,o,gate,up,down_proj |
| epochs | 3 | 数据量小时 2–3 即可 |
| batch size × grad accum | 1 × 8 | 等效 8 |
| learning rate | 2e-4 | cosine + 3% warmup |
| max seq len | 2048 | 数据集单条 < 2k token |
| optim | paged_adamw_8bit | 显存友好 |

显存建议（4-bit QLoRA，batch 1，grad-accum 8，seq 2048）：

| 基座 | 显存 | 可用显卡 |
|---|---|---|
| Qwen2.5-0.5B | ~4 GB | RTX 3060 12G |
| Qwen2.5-1.5B | ~6–8 GB | RTX 3060 12G / 4060 Ti 16G |
| Qwen2.5-7B | ~14–16 GB | RTX 4080 16G / A10 24G |
| Qwen2.5-14B | ~24–28 GB | A10 24G（紧）/ A100 40G |

### 3.3 训练命令

```bash
cd backend
python -m storycast.training.train_qlora \
  --dataset .data/training/dataset.jsonl \
  --base-model Qwen/Qwen2.5-1.5B-Instruct \
  --output-dir .data/training/adapter \
  --epochs 3 --batch-size 1 --grad-accum 8 --learning-rate 2e-4 \
  --lora-r 16 --lora-alpha 32 --max-seq-len 2048
```

产物：`adapter/adapter_config.json`、`adapter/adapter_model.safetensors`、tokenizer 文件。
日志通过 `logging`/`Trainer` 输出；`report_to=[]` 不依赖外部实验平台。

### 3.4 无 GPU：dry-run（本机已跑通）

```bash
cd backend
python -m storycast.training.train_qlora --dry-run --dataset .data/training/dataset.jsonl
```

输出：`cases` 数量、首条样本预览、完整 QLoRA 超参、显存建议与「本机不执行训练」说明；
该模式不导入 torch/transformers，CPU 上也秒级完成。若误在无 GPU 机器上直接训练，
脚本会明确报错「未检测到 CUDA GPU：本机不执行训练」。

## 4. 评测：before / after 对比协议

评测对象是**角色识别**：把故事文本喂给模型/抽取器，输出角色名列表，与金标比较。
`evaluate.py` 提供两种口径：

- **字符级**（`char_level_prf1`）：规范化（去标点/空白、小写）后的字符多重集 P/R/F1；
  对「小兔」vs「小兔子」这类边界错误有部分分，适合看微调是否改善边界。
- **实体级**（`entity_prf1`）：规范化名字的集合 P/R/F1，是业务严格口径（角色识别对/错）。

复现步骤：

```bash
cd backend

# 1) 准备金标（从已确认角色卡导出；每行 {id, characters:[...]}）
#    例如用 prepare_dataset.py 辅助生成，再由教研员复核

# 2) 基座模型预测 → before.jsonl；QLoRA + vLLM 预测 → after.jsonl（同格式）

# 3) 分别评测
python -m storycast.training.evaluate --gold gold.jsonl --pred before.jsonl
python -m storycast.training.evaluate --gold gold.jsonl --pred after.jsonl --baseline before.jsonl

# 4) 输出 JSON：micro/macro 的 char/entity P-R-F1、json_compliance_rate、before_after 差值
```

同一套数据、同一预测格式、只切换模型，才能对比。**指标只写实测数字**：
`docs/evaluation.md` 里的 mock 基线是实测值；LoRA 的提升必须在 GPU 机器上跑完上述协议后
把真实数字填进报告，不得把预期当结论。

> 预期区间（**未在本机实测，仅作排期参考**）：同规模小模型做 NER 风格指令微调，
> 实体级 F1 相对基座通常有 **+3 ~ +10 个百分点**量级的提升，主要来自长尾（漏角色、合并、
> 别名/关系）；若长尾数据质量差或基座过小，也可能持平。请以 `evaluate.py` 的实测差值为准。

## 5. 部署：vLLM 加载 LoRA adapter

```bash
# GPU 机器（adapter 由 §3 产出）
cd backend
python -m storycast.training.serve_vllm \
  --base-model Qwen/Qwen2.5-1.5B-Instruct \
  --adapter .data/training/adapter --port 8000

# 打印出的关键命令等价于：
# vllm serve Qwen/Qwen2.5-1.5B-Instruct \
#   --enable-lora --lora-modules storycast=.data/training/adapter \
#   --max-lora-rank 32 --max-model-len 4096 --port 8000

# 冒烟（endpoint 已启动时）
python -m storycast.training.serve_vllm --check --port 8000
```

把打印的环境变量写入 `.env` 后重启后端（**不要提交真实 key**）：

```bash
LLM_MODE=auto
BASE_URL=http://127.0.0.1:8000/v1
API_KEY=EMPTY
MODEL_NAME=storycast
```

`/api/health` 的 `llm` 字段会显示 `model=storycast`；业务链路无需改代码。
注意：训练数据只覆盖角色识别任务，角色对话/故事生成质量可能弱于通用大模型——
演示时可让抽取链路走 adapter、对话/故事仍走原模型（即部署两个模型端点，分别配置）。

## 6. 复现清单（从零到部署）

```bash
cd backend

# 1) 构建数据（本机即可）
python -m storycast.training.prepare_dataset --stats
python -m storycast.training.prepare_dataset --check

# 2) 校验训练配置（本机无 GPU 也可）
python -m storycast.training.train_qlora --dry-run

# 3) GPU 机器：安装依赖 → 训练 → 输出 adapter
pip install -r requirements-train.txt
python -m storycast.training.train_qlora --dataset .data/training/dataset.jsonl --output-dir .data/training/adapter

# 4) GPU 机器：vLLM serving + 冒烟
python -m storycast.training.serve_vllm --base-model Qwen/Qwen2.5-1.5B-Instruct --adapter .data/training/adapter
python -m storycast.training.serve_vllm --check

# 5) 评测 before/after（同一 gold & 预测格式）
python -m storycast.training.evaluate --gold gold.jsonl --pred before.jsonl
python -m storycast.training.evaluate --gold gold.jsonl --pred after.jsonl --baseline before.jsonl

# 6) 把实测数字写回 docs/evaluation.md / 报告；离线 demo 仍可继续用 mock
```

## 7. 风险与限制

- **无 GPU 不训练**：本机只验证数据构建、dry-run 配置与评测工具；任何训练数值都必须来自 GPU 机器实测。
- **样本量小**：演示库只有几本书，真实微调建议积累 ≥ 数百条确认样本后再做，否则容易过拟合/回退基座能力。
- **数据即产品数据**：角色名/关系来自教师确认卡，导出前请确认无敏感内容；JSONL 属于生成物，不提交 git。
- **任务单一**：adapter 只学角色识别；不要用同一 adapter 承担故事/对话生成。
- **评测口径固定**：`evaluate.py` 只算名字层面的 P/R/F1；情节/人设忠实度由 `quality/evaluator.py` 的对话评测负责，两者不要混用。
- **版本兼容**：`trl`/`transformers`/`vllm` API 迭代快，requirements-train.txt 给出下界；当前脚本用原生 `Trainer` 训练（trl 保留给后续 SFTTrainer 方案），若升级后参数不兼容，按报错调整 `train_qlora.py` 的 `TrainingArguments` 字段并更新本文件。
