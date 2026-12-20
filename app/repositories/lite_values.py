"""Small dimension dictionaries: indexed equality + bounded character BM25."""

import math
import os
import re
from collections import Counter
from dataclasses import asdict

from sqlalchemy import text

from app.clients.mysql_client_manager import meta_mysql_client_manager
from app.entities.value_info import ValueInfo
from app.repositories.es.value_es_repository import ValueESRepository


def tokens(s):
    for word in re.findall(r"[a-z0-9]+|[一-鿿]+", s.lower()):
        yield word
        if word[0] >= "一" and len(word) > 1:
            yield from word
            if len(word) > 2:
                yield from (word[i : i + 2] for i in range(len(word) - 1))


def rank(keyword, rows, threshold, limit):
    terms = set(tokens(keyword))
    if not terms or not rows:
        return []
    docs = [Counter(tokens(row.value)) for row in rows]
    lengths = [sum(d.values()) for d in docs]
    avg = sum(lengths) / len(rows) or 1
    freq = Counter(term for d in docs for term in terms.intersection(d))
    scored = []
    for row, doc, n in zip(rows, docs, lengths):
        score = sum(
            math.log(1 + (len(rows) - freq[t] + 0.5) / (freq[t] + 0.5))
            * doc[t]
            * 2.2
            / (doc[t] + 1.2 * (0.25 + 0.75 * n / avg))
            for t in terms.intersection(doc)
        )
        if keyword.lower() in row.value.lower() or row.value.lower() in keyword.lower():
            score += 5
        if score >= threshold:
            scored.append((score, row))
    return [r for _, r in sorted(scored, key=lambda x: (-x[0], x[1].id))[:limit]]


class LiteValues:
    async def ensure_index(self):
        async with meta_mysql_client_manager.session_factory() as session:
            await session.execute(
                text("""CREATE TABLE IF NOT EXISTS lite_values (
                id VARCHAR(512) PRIMARY KEY, column_id VARCHAR(160) NOT NULL,
                value VARCHAR(320) NOT NULL, INDEX(value)) CHARSET=utf8mb4""")
            )
            await session.commit()

    async def index(self, values):
        async with meta_mysql_client_manager.session_factory() as session:
            await session.execute(text("DELETE FROM lite_values"))
            for i in range(0, len(values), 250):
                await session.execute(
                    text(
                        "INSERT IGNORE INTO lite_values (id,column_id,value) VALUES (:id,:column_id,:value)"
                    ),
                    [asdict(v) for v in values[i : i + 250]],
                )
            await session.commit()

    async def search(self, keyword, score_threshold=0.6, limit=20):
        keyword = keyword.strip()
        if not keyword:
            return []
        async with meta_mysql_client_manager.session_factory() as session:

            async def fetch(condition, cap):
                result = await session.execute(
                    text(
                        "SELECT id,value,column_id FROM lite_values WHERE "
                        + condition
                        + " ORDER BY id LIMIT :cap"
                    ),
                    {
                        "q": keyword,
                        "cap": cap,
                        "part": "%"
                        + keyword.replace("!", "!!")
                        .replace("%", "!%")
                        .replace("_", "!_")
                        + "%",
                    },
                )
                return [ValueInfo(**r) for r in result.mappings()]

            exact = await fetch("value=:q", limit)
            if exact:
                return exact
            rows = await fetch("value LIKE :part ESCAPE '!'", 256)
            if not rows:
                rows = await fetch("1=1", 1500)
        return rank(keyword, rows, score_threshold, limit)


def value_repository(client):
    return (
        LiteValues()
        if os.getenv("SHOPKEEPER_MODE") == "lite"
        else ValueESRepository(client)
    )
