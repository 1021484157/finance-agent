"""研究笔记检索。只为已通过权限、版本与时点筛选的候选打分，向量推理始终留在本机。"""

from collections import Counter
from functools import lru_cache
from hashlib import sha256
from math import log1p
import re

from finance_agent.memory.wiki_catalog import note_catalog
from finance_agent.paths import ROOT


MODEL_DIR = ROOT / "data/models/bge-small-zh-v1.5"
# 固定 Xenova/bge-small-zh-v1.5 的量化 ONNX 版本。文件缺失时只用 BM25，不自行联网。
MODEL_FILES = {
    "model_quantized.onnx": "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
    "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
}
VECTOR_FLOOR = 0.55  # 本地 BGE 的余弦候选下限，不等于答案可信度。
RRF_OFFSET = 8      # 小候选集用较小的排名常数，让首条与末条保持区分。


def tokens(text):
    """中文使用相邻双字，英文和数字按完整词，保留重复词频给 BM25。"""
    return re.findall(r"[a-z0-9.]+", text.casefold()) + re.findall(r"(?=([\u3400-\u9fff]{2}))", text)


def lexical_scores(terms, documents):
    """按本次可见笔记计算 BM25。不可见文档不参与 IDF 或平均长度。"""
    lengths = [doc.total() for doc in documents]
    avg = sum(lengths) / len(documents) or 1
    scores = [0.0] * len(documents)
    for term in sorted(terms):
        df = sum(term in doc for doc in documents)
        weight = log1p((len(documents) - df + 0.5) / (df + 0.5))
        for i, doc in enumerate(documents):
            freq = doc[term]
            scores[i] += weight * freq * 2.2 / (freq + 1.2 * (0.25 + 0.75 * lengths[i] / avg))
    return scores


@lru_cache(maxsize=1)
def local_encoder():
    """只加载经过校验的本机模型。复用推理实例，用户原问不缓存、不写入向量库。"""
    if not all((MODEL_DIR / name).is_file() for name in MODEL_FILES):
        return None, "未安装向量模型"
    for name, expected in MODEL_FILES.items():
        if sha256((MODEL_DIR / name).read_bytes()).hexdigest() != expected:
            return None, "模型文件校验失败"
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(MODEL_DIR / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=384)
    tokenizer.enable_padding()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    session = ort.InferenceSession(str(MODEL_DIR / "model_quantized.onnx"), sess_options=options,
                                   providers=["CPUExecutionProvider"])

    def encode(texts):
        batch = tokenizer.encode_batch(texts)
        fields = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}
        inputs = {name: np.asarray([getattr(row, key) for row in batch], dtype=np.int64)
                  for name, key in fields.items()}
        vectors = session.run(None, inputs)[0][:, 0, :]
        return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9)

    return encode, None


def vector_scores(query, documents, cache):
    """按文本指纹复用本仓笔记向量。修改后自然失效，分小批在 CPU 上推理。"""
    encode, reason = local_encoder()
    if not encode:
        return None, reason
    query_vec = encode([query])[0]
    keys = [sha256(text.encode()).digest() for text in documents]
    vectors = [cache.get(key) for key in keys]
    missing = [i for i, vector in enumerate(vectors) if vector is None]
    for start in range(0, len(missing), 8):
        indices = missing[start:start + 8]
        for i, vector in zip(indices, encode([documents[i] for i in indices]), strict=True):
            if len(cache) >= 256:
                cache.pop(next(iter(cache)))
            cache[keys[i]] = vectors[i] = vector
    return [float(v @ query_vec) for v in vectors], None


def rank_notes(notes, query, keywords, *, current_only, prefer, cache, diagnostics):
    """原问、助手改写与本地语义各自排名，再融合。自动注入仍要求有主题字词命中。"""
    if diagnostics is not None:
        diagnostics.update(方式=["BM25"], 改写词=list(keywords))
    if not notes or (not query and not keywords):
        return notes
    identities = {term for n in notes for term in (n["stock"], n["symbol"], n["symbol"].split(".")[-1]) if term}
    topic = query
    named = set()
    for name in sorted(identities, key=len, reverse=True):
        if name in query:
            named.add(name)
            topic = topic.replace(name, " ")
    topic = topic.strip()
    texts = [" ".join(n.get(k, "") for k in ("title", "topic", "description", "finding", "next_check")) for n in notes]
    # 主动查档可直接按栏目、标签找笔记。自动注入仍要求原研究主题命中。
    if not current_only:
        for i, note in enumerate(notes):
            catalog = note_catalog(note)
            texts[i] += " " + " ".join(catalog["categories"] + catalog["tags"])
    documents = [Counter(tokens(text)) for text in texts]
    lexical = lexical_scores(set(tokens(topic)), documents)
    rewritten = lexical_scores(set(tokens(" ".join(keywords))), documents) if keywords else []
    scores = [0.0] * len(notes)

    def vote(values, threshold):
        ordered = sorted((i for i, v in enumerate(values) if v > threshold), key=values.__getitem__, reverse=True)
        for rank, i in enumerate(ordered, 1):
            scores[i] += 1 / (RRF_OFFSET + rank)

    vote(lexical, 0)
    if rewritten:
        vote(rewritten, 0)
    semantic = None
    if cache is not None and len(topic) >= 4:
        try:
            semantic, reason = vector_scores(topic, texts, cache)
        except Exception as exc:
            # 可选依赖或本地运行时故障不能中断查档。只记录错误类型，不记录本机路径。
            reason = type(exc).__name__
        if semantic is not None:
            vote(semantic, VECTOR_FLOOR)
            if diagnostics is not None:
                diagnostics["方式"].append("BGE")
        elif diagnostics is not None:
            diagnostics["向量降级"] = reason
    matches = []
    for i, note in enumerate(notes):
        identity = (note["stock"], note["symbol"], note["symbol"].split(".")[-1])
        if current_only and not lexical[i]:
            continue
        if not scores[i] and (keywords or not named.intersection(identity)):
            continue
        # 同分时仍优先已核实的目标类型，最后沿用查档的时点顺序。
        preferred = note.get("kind", "judgment") == prefer
        matches.append(((note["wiki_state"] == "available", scores[i], preferred,
                         semantic[i] if semantic is not None else 0), note))
    return [note for _, note in sorted(matches, key=lambda row: row[0], reverse=True)]
