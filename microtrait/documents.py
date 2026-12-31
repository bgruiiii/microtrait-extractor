"""每篇研究一个文件夹。准备、模型调用与结果审核互相独立。"""
import base64
import io
import json
from pathlib import Path

from .catalog import active_targets
from .files import digest, read_json, write_json
from .records import COMMON, GROUPS

PROMPT = Path(__file__).with_name("prompt.md")
FORMATS = {".pdf", ".docx", ".txt", ".md"}


def blocks(path, content):
    ext = path.suffix.lower()
    if ext == ".pdf":
        import pymupdf
        with pymupdf.open(stream=content, filetype="pdf") as doc:
            if doc.needs_pass:
                raise ValueError(f"PDF 有密码，无法读取 {path.name}")
            for i, page in enumerate(doc, 1):
                yield f"p{i}", page.get_text("text", sort=True)
    elif ext == ".docx":
        from docx import Document
        from docx.text.paragraph import Paragraph
        doc = Document(io.BytesIO(content))
        for i, block in enumerate(doc.iter_inner_content(), 1):
            if isinstance(block, Paragraph):
                if block.text.strip():
                    yield f"para{i}", block.text
            else:
                text = "\n".join(" | ".join(c.text for c in r.cells) for r in block.rows)
                yield f"table{i}", text
    else:
        yield "text", content.decode("utf-8-sig")


def prepare(folder, data):
    folder = Path(folder).resolve(strict=True)
    if not folder.is_dir():
        raise ValueError("每篇文献需提供一个独立目录")
    sources = [p for p in folder.iterdir() if p.is_file() and not p.name.startswith(("~$", "."))]
    main = [p for p in sources if p.stem.lower() == "main" and p.suffix.lower() in FORMATS]
    if len(main) != 1:
        raise ValueError(f"{folder.name} 应恰好有一份 main.pdf、main.docx、main.txt 或 main.md")
    others = sorted(set(sources) - set(main))
    unexpected = [p.name for p in others if p.suffix.lower() not in FORMATS or
                  not (p.stem.lower() == "si" or p.stem.lower().startswith("si_"))]
    if unexpected:
        raise ValueError(f"未识别的文件 {unexpected}，请确认是否为附件并按 si_1.pdf 等方式命名")
    version, _ = active_targets(data)
    files, pages, warnings = {}, {}, []
    for number, path in enumerate(main + others):
        role = f"si{number}" if number else "main"
        content = path.read_bytes()
        files[role] = {"name": path.name, "sha256": digest(content)}
        if path.suffix.lower() == ".docx":
            warnings.append(f"{path.name} 读取文字和表格，嵌入图请另存为 PDF 再核对")
        n = 0
        for key, text in blocks(path, content):
            n += 1
            label = f"{role}:{key}"
            pages[label] = text
            if not text.strip():
                warnings.append(f"{label} 无文本，请核对原图")
        if not n:
            raise ValueError(f"{path.name} 没有可用内容")

    instructions = PROMPT.read_text(encoding="utf-8").replace(
        "{groups}", "\n".join(f"{k}：{'、'.join(v)}" for k, v in GROUPS.items())
    ).replace("{common}", "、".join(COMMON))
    pages = {k: v.replace("\r\n", "\n").replace("\r", "\n") for k, v in pages.items()}
    source_text = "\n\n".join(f"--- [{k}] ---\n{v}" for k, v in pages.items())
    prompt = instructions + "\n\n" + source_text
    meta = {"study_id": folder.name, "catalog": version, "files": files,
            "warnings": warnings, "prompt_sha256": digest(prompt.encode()),
            "blocks_sha256": digest(json.dumps(pages, sort_keys=True).encode())}
    run = Path(data) / "runs" / folder.name / digest(json.dumps(meta, sort_keys=True).encode())[:16]
    run.mkdir(parents=True, exist_ok=True)
    if (run / "manifest.json").exists():
        if (read_json(run / "manifest.json") != meta or read_json(run / "blocks.json") != pages
                or (run / "prompt.txt").read_text(encoding="utf-8") != prompt):
            raise ValueError("已保存的文献快照被更改，请先核对")
    else:
        write_json(run / "blocks.json", pages)
        (run / "prompt.txt").write_text(prompt, encoding="utf-8")
        write_json(run / "manifest.json", meta)
    return run


def images(folder, files):
    import pymupdf
    for role, info in files.items():
        path = Path(folder) / info["name"]
        if path.suffix.lower() != ".pdf":
            continue
        raw = path.read_bytes()
        if digest(raw) != info["sha256"]:
            raise ValueError("原件已变化，请重新准备")
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            for i, page in enumerate(doc, 1):
                pix = page.get_pixmap(dpi=125, alpha=False)
                data = base64.b64encode(pix.tobytes("png")).decode("ascii")
                yield {"type": "text", "text": f"[{role}:p{i}]"}
                yield {"type": "image_url", "image_url": {"url": "data:image/png;base64," + data}}


def extract(folder, run, model, visual=False, client=None):
    """Only this explicit command may contact a model. Never send catalog or history."""
    if (run / "response.json").exists():
        raise ValueError("已有 response.json，拒绝覆盖，可直接运行 check；重新提取请先备份并移开旧回复")
    content = (run / "prompt.txt").read_text(encoding="utf-8")
    meta = read_json(run / "manifest.json")
    if digest(content.encode()) != meta["prompt_sha256"]:
        raise ValueError("提示词或原文内容已变化，请核对")
    if not visual and not any(v.strip() for v in read_json(run / "blocks.json").values()):
        raise ValueError("整篇没有可读文本，未调用模型。请提供有文字层的文档或使用 --images")
    if visual:
        content = [{"type": "text", "text": content}, *images(folder, meta["files"])]
    if client is None:
        from openai import OpenAI
        client = OpenAI(timeout=600, max_retries=1)
    reply = client.chat.completions.create(
        model=model, messages=[{"role": "user", "content": content}],
        response_format={"type": "json_object"},
    )
    choice = reply.choices[0]
    text = choice.message.content or ""
    if choice.finish_reason != "stop":
        write_json(run / "incomplete.json", {"reason": choice.finish_reason, "text": text})
        raise ValueError(f"模型返回未完成 ({choice.finish_reason})，已隔离，未作为有效结果")
    try:
        parsed = json.loads(text)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("records"), list):
            raise ValueError("缺少 records 数组")
    except ValueError:
        write_json(run / "incomplete.json", {"text": text})
        raise
    write_json(run / "provider.json", {"model": model, "images": visual, "raw_sha256": digest(text.encode())})
    write_json(run / "response.json", parsed)
