"""
title: Paperless-ngx RAG
author: Julian Lugod (patched by VitaPokorny)
version: 1.5
license: MIT
description: Connects to Paperless-ngx, retrieves matching passages and injects them into the LLM context with citation links.
"""

from typing import List, Optional, Callable, Awaitable, Any, Dict
from pydantic import BaseModel, Field
import requests
import time
import re

STOPWORDS = {
    "aby",
    "ale",
    "ani",
    "ano",
    "asi",
    "až",
    "bez",
    "by",
    "byl",
    "byla",
    "bylo",
    "být",
    "co",
    "či",
    "další",
    "dlouho",
    "do",
    "ho",
    "jak",
    "jaká",
    "jaké",
    "jaký",
    "jako",
    "je",
    "jeho",
    "jej",
    "ji",
    "jsem",
    "jsi",
    "jsme",
    "jsou",
    "jste",
    "já",
    "kde",
    "kdo",
    "kdy",
    "kolik",
    "která",
    "které",
    "který",
    "ke",
    "mají",
    "mám",
    "máte",
    "mě",
    "mi",
    "mít",
    "mně",
    "mohu",
    "můj",
    "můžeš",
    "má",
    "mého",
    "mých",
    "mé",
    "na",
    "nad",
    "nám",
    "náš",
    "ne",
    "nebo",
    "než",
    "ní",
    "nic",
    "od",
    "pak",
    "po",
    "pod",
    "pro",
    "proč",
    "prosím",
    "při",
    "se",
    "si",
    "své",
    "svých",
    "tak",
    "také",
    "tě",
    "ten",
    "to",
    "tu",
    "ty",
    "už",
    "vám",
    "váš",
    "ve",
    "za",
    "ze",
    "že",
    "the",
    "and",
    "or",
    "of",
    "to",
    "in",
    "on",
    "for",
    "with",
    "is",
    "are",
    "my",
    "me",
    "you",
    "can",
    "could",
    "please",
    "this",
    "that",
    "about",
    "from",
    "would",
    "like",
    "want",
    "how",
    "long",
    "what",
    "who",
}


class Filter:
    class Valves(BaseModel):
        PAPERLESS_URL: str = Field(
            default="",
            description="Your Paperless-ngx instance URL (no trailing slash)",
        )
        PAPERLESS_TOKEN: str = Field(
            default="", description="API Token from Paperless (My Profile > Tokens)"
        )
        TOP_K: int = Field(default=5, description="How many documents to retrieve")
        EXCERPT_WINDOW: int = Field(
            default=450,
            description="Chars of context on each side of every keyword match",
        )
        INJECT_FULL_CONTENT: bool = Field(
            default=False,
            description="If True, also dump full doc content (reintroduces needle-in-haystack; leave OFF).",
        )
        SHOW_CITATIONS: bool = Field(
            default=True,
            description="Emit retrieved passages as visible citations in the UI.",
        )
        ENABLE_CITATION_LINKS: bool = Field(
            default=True,
            description="Force the LLM to link back to the source document.",
        )
        STRICT_GROUNDING: bool = Field(
            default=True,
            description="Answer only from retrieved docs; say so when nothing is found.",
        )

    def __init__(self):
        self.valves = self.Valves()

    def _get_headers(self):
        return {
            "Authorization": f"Token {self.valves.PAPERLESS_TOKEN}",
            "Accept": "application/json",
        }

    def _keywords(self, text: str) -> List[str]:
        tokens = re.findall(r"\w+", text.lower(), flags=re.UNICODE)
        kw = [t for t in tokens if len(t) > 2 and t not in STOPWORDS]
        return list(dict.fromkeys(kw))

    def _passages(self, content: str, terms: List[str]) -> str:
        """Concatenated windows around EVERY matching term (deduped/merged), so the
        answer-bearing lines are surfaced without dumping the whole document."""
        low = content.lower()
        w = self.valves.EXCERPT_WINDOW
        spans = []
        for t in terms:
            pos = 0
            for _ in range(3):  # a few occurrences per term
                p = low.find(t, pos)
                if p == -1:
                    break
                spans.append((max(0, p - w), min(len(content), p + len(t) + w)))
                pos = p + len(t)
        if not spans:
            return ""
        spans.sort()
        merged = [list(spans[0])]
        for s, e in spans[1:]:
            if s <= merged[-1][1] + 60:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        parts = []
        for s, e in merged:
            snip = content[s:e].strip()
            parts.append(
                ("…" if s > 0 else "") + snip + ("…" if e < len(content) else "")
            )
        return "\n[…]\n".join(parts)

    def _query_paperless(self, query: str) -> List[Dict]:
        if not query:
            return []
        url = f"{self.valves.PAPERLESS_URL}/api/documents/"
        params = {"query": query, "page_size": self.valves.TOP_K}
        resp = requests.get(url, headers=self._get_headers(), params=params, timeout=10)
        resp.raise_for_status()
        return resp.json().get("results", [])

    def _search_paperless(self, query: str) -> List[Dict]:
        if not self.valves.PAPERLESS_TOKEN or not self.valves.PAPERLESS_URL:
            print("Paperless RAG: URL or TOKEN valve is empty.")
            return []

        url = f"{self.valves.PAPERLESS_URL}/api/documents/"
        kw = self._keywords(query)
        if not kw:
            kw = re.findall(r"\w+", query.lower(), flags=re.UNICODE)

        # Paperless full-text is AND by default. AND first (precise); if empty, OR (recall).
        try:
            results = self._query_paperless(" ".join(kw))
            if not results and len(kw) > 1:
                results = self._query_paperless(" OR ".join(kw))
        except Exception as e:
            print(f"Paperless connection failed: {e}")
            return []

        docs = []
        for doc in results:
            try:
                doc_id = doc.get("id")
                content = (doc.get("content") or "").strip()
                if not content:
                    dr = requests.get(
                        f"{url}{doc_id}/", headers=self._get_headers(), timeout=10
                    )
                    if dr.status_code == 200:
                        content = (dr.json().get("content") or "").strip()
                if not content:
                    continue
                passages = (
                    self._passages(content, kw) or content[:1500]
                )  # fallback: head of doc
                docs.append(
                    {
                        "id": doc_id,
                        "title": doc.get("title", f"Document {doc_id}"),
                        "created": (doc.get("created") or "")[:10],
                        "passages": passages,
                        "content": content[:100000],
                        "view_url": f"{self.valves.PAPERLESS_URL}/api/documents/{doc_id}/preview/",
                    }
                )
            except Exception as e:
                print(f"Failed to fetch doc {doc.get('id')}: {e}")
                continue
        return docs

    def _format_context(self, docs: List[Dict]) -> str:
        ctx = "### REFERENCE DOCUMENTS (matched passages from Paperless-ngx):\n"
        for d in docs:
            ctx += f"\n---\n**Title:** {d['title']}\n**Date:** {d['created']}\n**Link:** {d['view_url']}\n"
            ctx += f"**Matched passages:**\n{d['passages']}\n"
            if self.valves.INJECT_FULL_CONTENT:
                ctx += f"**Full content:**\n{d['content']}\n"
        ctx += "\n---\n### INSTRUCTIONS:\n"
        if self.valves.ENABLE_CITATION_LINKS:
            ctx += (
                "1. Answer using the matched passages above.\n"
                "2. Cite sources as Markdown links using the EXACT Link given, format `[Title](Link)`.\n"
                "3. Never invent, shorten, or alter links; use the provided Link values verbatim.\n"
            )
        if self.valves.STRICT_GROUNDING:
            ctx += "4. Answer ONLY from these passages. If they do not contain the answer, say so explicitly.\n"
        return ctx

    def _inject(self, messages: list, block: str):
        if messages and messages[0]["role"] == "system":
            messages[0]["content"] += f"\n\n{block}"
        else:
            messages.insert(
                0,
                {
                    "role": "system",
                    "content": f"You are a helpful assistant.\n\n{block}",
                },
            )

    async def inlet(
        self,
        body: dict,
        __event_emitter__: Callable[[Any], Awaitable[None]] = None,
        user: Optional[dict] = None,
    ) -> dict:
        messages = body.get("messages", [])
        if not messages or messages[-1]["role"] != "user":
            return body
        query = messages[-1]["content"]

        if __event_emitter__:
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {
                        "description": "🔍 Searching Knowledgebase...",
                        "done": False,
                    },
                }
            )

        t0 = time.time()
        docs = self._search_paperless(query)
        elapsed = time.time() - t0

        if docs:
            self._inject(messages, self._format_context(docs))
            # Visible citations so you can SEE what was retrieved.
            if self.valves.SHOW_CITATIONS and __event_emitter__:
                for d in docs:
                    try:
                        await __event_emitter__(
                            {
                                "type": "citation",
                                "data": {
                                    "document": [d["passages"]],
                                    "metadata": [{"source": d["view_url"]}],
                                    "source": {
                                        "name": d["title"],
                                        "url": d["view_url"],
                                    },
                                },
                            }
                        )
                    except Exception as e:
                        print(f"citation emit failed: {e}")
            status_msg = f"✅ Found {len(docs)} documents ({elapsed:.2f}s)"
        else:
            if self.valves.STRICT_GROUNDING:
                self._inject(
                    messages,
                    (
                        "### REFERENCE DOCUMENTS (from Paperless-ngx):\nNo documents matched this query.\n"
                        "### INSTRUCTIONS:\nTell the user no matching documents were found, and do not invent facts."
                    ),
                )
            status_msg = "⚠️ No matching documents found."

        if __event_emitter__:
            await __event_emitter__(
                {"type": "status", "data": {"description": status_msg, "done": True}}
            )

        body["messages"] = messages
        return body
