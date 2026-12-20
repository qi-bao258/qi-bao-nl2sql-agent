"""Bounded remote embedding client with an offline lexical option."""

import asyncio
import hashlib
import json
import math
import os
import zlib
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import httpx
from cryptography.fernet import Fernet

from app.core.workspace_models import directory
from app.repositories.lite_values import tokens


def provider_url():
    url = os.getenv("EMBEDDING_BASE_URL", "https://api.siliconflow.cn/v1").rstrip("/")
    if not url.startswith("https://"):
        raise ValueError("Embedding 服务必须使用 HTTPS")
    return url


def selected():
    root = directory()
    path = root / "embedding.enc"
    if path.exists():
        data = json.loads(
            Fernet((root / "master.key").read_bytes()).decrypt(path.read_bytes())
        )
        if data["url"] != provider_url():
            raise ValueError("Embedding 服务地址与保存的密钥不匹配")
        return data["model"], data["key"]
    return os.getenv("EMBEDDING_MODEL", "BAAI/bge-large-zh-v1.5"), os.getenv(
        "EMBEDDING_API_KEY", ""
    )


def lexical_vector(text, size=1024):
    v = [0.0] * size
    for term in tokens(text):
        v[zlib.crc32(term.encode()) % size] += 1
    return v


class LiteEmbeddings:
    def __init__(self, model, key, size=1024):
        self.model = model
        self.key = key
        self.size = size
        self.url = provider_url()
        self.gate = asyncio.Semaphore(2)
        identity = f"{self.url}/{model}" if key else "lexical-v1"
        digest = hashlib.sha256(f"{identity}:{size}".encode())
        for p in ("conf/meta_config.yaml", "conf/sql_examples.jsonl"):
            digest.update(Path(p).read_bytes())
        self.namespace = "lite_" + digest.hexdigest()[:12] + "_"

    async def aembed_query(self, text):
        return (await self.aembed_documents([text]))[0]

    async def aembed_documents(self, texts):
        if not self.key:
            return [lexical_vector(s, self.size) for s in texts]
        result = []
        async with (
            self.gate,
            httpx.AsyncClient(timeout=35, follow_redirects=False) as client,
        ):
            for start in range(0, len(texts), 8):
                batch = texts[start : start + 8]
                response = await client.post(
                    self.url + "/embeddings",
                    headers={"Authorization": "Bearer " + self.key},
                    json={
                        "model": self.model,
                        "input": batch,
                        "encoding_format": "float",
                    },
                )
                if response.status_code != 200:
                    raise ValueError(f"Embedding 请求失败 HTTP {response.status_code}")
                rows = sorted(response.json()["data"], key=lambda r: r["index"])
                if [r["index"] for r in rows] != list(range(len(batch))):
                    raise ValueError("Embedding 批次不完整")
                for row in rows:
                    v = row["embedding"]
                    if len(v) != self.size or not all(math.isfinite(i) for i in v):
                        raise ValueError("Embedding 向量维度或内容错误")
                    result.append(v)
        return result


def collection(name):
    if os.getenv("SHOPKEEPER_MODE") != "lite":
        return name
    from app.clients.embedding_client_manager import embedding_client_manager

    return embedding_client_manager.client.namespace + name


async def build_examples(client, repository):
    rows = [
        json.loads(line)
        for line in Path("conf/sql_examples.jsonl")
        .read_text(encoding="utf8")
        .splitlines()
        if line.strip()
    ]
    questions = [r["question"] for r in rows]
    ids = [str(uuid5(NAMESPACE_URL, q)) for q in questions]
    await repository.ensure_collection()
    await repository.upsert(
        ids,
        await client.aembed_documents(questions),
        [
            dict(id=i, question=r["question"], sql=r["expected_sql"])
            for i, r in zip(ids, rows)
        ],
    )
