"""
title: Paperless-ngx RAG
author: Julian Lugod
version: 1.0
license: MIT
description: Connects to Paperless-ngx to retrieve documents and inject them into the LLM context with citation links. (No embedding and reranking yet.)
"""

from typing import List, Optional, Callable, Awaitable, Any, Dict
from pydantic import BaseModel, Field
import requests
import time
import os


class Filter:
    class Valves(BaseModel):
        # Configuration Settings
        PAPERLESS_URL: str = Field(
            default="",
            description="Your Paperless-ngx instance URL (no trailing slash)",
        )
        PAPERLESS_TOKEN: str = Field(
            default="",
            description="API Token from Paperless (My Profile > Tokens)",
        )
        TOP_K: int = Field(default=5, description="How many documents to retrieve")
        SEARCH_FULL_CONTENT: bool = Field(
            default=True,
            description="If True, searches full OCR content. If False, searches Titles only (faster).",
        )
        ENABLE_CITATION_LINKS: bool = Field(
            default=True,
            description="Force the LLM to link back to the source document.",
        )

    def __init__(self):
        self.valves = self.Valves()

    def _get_headers(self):
        return {
            "Authorization": f"Token {self.valves.PAPERLESS_TOKEN}",
            "Accept": "application/json; version=2",
        }

    def _search_paperless(self, query: str) -> List[Dict]:
        if not self.valves.PAPERLESS_TOKEN:
            return []

        # 1. Search API
        search_url = f"{self.valves.PAPERLESS_URL}/api/documents/"
        params = {
            "query": query,
            "page_size": self.valves.TOP_K,
            "ordering": "-created",
        }

        try:
            resp = requests.get(
                search_url, headers=self._get_headers(), params=params, timeout=5
            )
            resp.raise_for_status()
            results = resp.json().get("results", [])
        except Exception as e:
            print(f"Paperless connection failed: {e}")
            return []

        # 2. Fetch Content (N+1 Fetch)
        # We need to fetch details to get the actual OCR content
        documents = []
        for doc in results:
            try:
                doc_id = doc.get("id")
                # Fetch full document details
                doc_resp = requests.get(
                    f"{search_url}{doc_id}/", headers=self._get_headers(), timeout=5
                )
                if doc_resp.status_code == 200:
                    data = doc_resp.json()
                    content = data.get("content", "").strip()

                    if content:
                        documents.append(
                            {
                                "id": doc_id,
                                "title": data.get("title", f"Document {doc_id}"),
                                "created": data.get("created", "")[:10],  # YYYY-MM-DD
                                "content": content[
                                    :100000
                                ],  # Limit chars per doc to save tokens
                                "view_url": f"{self.valves.PAPERLESS_URL}/api/documents/{doc_id}/preview/",
                            }
                        )
            except Exception as e:
                print(f"Failed to fetch doc {doc.get('id')}: {e}")
                continue

        return documents

    def _format_context(self, docs: List[Dict]) -> str:
        """Formats the documents into a strict System Prompt block."""
        if not docs:
            return ""

        context_str = "### REFERENCE DOCUMENTS (FROM PAPERLESS-NGX):\n"

        for doc in docs:
            context_str += (
                f"\n---\n"
                f"**Title:** {doc['title']}\n"
                f"**Date:** {doc['created']}\n"
                f"**Link:** {doc['view_url']}\n"
                f"**Content Snippet:**\n{doc['content']}\n"
            )

        context_str += "\n---\n"

        if self.valves.ENABLE_CITATION_LINKS:
            context_str += (
                "### INSTRUCTIONS:\n"
                "1. Answer the user's question using the documents above.\n"
                "2. ALWAYS cite your sources using Markdown links.\n"
                "3. Format: `[Title](Link)`.\n"
                #                "4. Only answer based on the knowledgebase.\n"
            )

        return context_str

    async def inlet(
        self,
        body: dict,
        __event_emitter__: Callable[[Any], Awaitable[None]] = None,
        user: Optional[dict] = None,
    ) -> dict:

        # 1. Validation
        messages = body.get("messages", [])
        if not messages:
            return body

        # Only run on the last user message
        last_msg = messages[-1]
        if last_msg["role"] != "user":
            return body

        query = last_msg["content"]

        # 2. UI Status Update: "Searching..."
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

        # 3. Perform Search
        start_t = time.time()
        docs = self._search_paperless(query)
        end_t = time.time()

        # 4. Context Injection
        if docs:
            context_block = self._format_context(docs)

            # METHOD: System Prompt Injection (Stronger than User Injection)
            # Check if a System prompt exists at index 0
            if messages[0]["role"] == "system":
                messages[0]["content"] += f"\n\n{context_block}"
            else:
                # Insert a new System prompt
                messages.insert(
                    0,
                    {
                        "role": "system",
                        "content": f"You are a helpful assistant.\n\n{context_block}",
                    },
                )

            status_msg = f"✅ Found {len(docs)} documents ({end_t - start_t:.2f}s)"
        else:
            status_msg = "⚠️ No matching documents found."

        # 5. UI Status Update: Done
        if __event_emitter__:
            await __event_emitter__(
                {"type": "status", "data": {"description": status_msg, "done": True}}
            )

        # 6. Return modified body
        body["messages"] = messages
        return body
