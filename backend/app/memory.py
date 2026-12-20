import asyncio
import concurrent.futures
import hashlib
import logging
from .db import db
from .config import HINDSIGHT_BASE_URL, HINDSIGHT_API_KEY

logger = logging.getLogger(__name__)


class MemoryService:
    """Hindsight-first memory adapter with a durable SQLite fallback for offline demos."""
    def __init__(self):
        self.client = None
        self._sdk_cls = None
        self._base_url = HINDSIGHT_BASE_URL.rstrip("/") if HINDSIGHT_BASE_URL else ""
        self._api_key = HINDSIGHT_API_KEY
        self.mode = "local"
        self._ensured_banks = set()
        if self._base_url:
            try:
                from hindsight_client import Hindsight
                self._sdk_cls = Hindsight
                self.client = Hindsight(base_url=self._base_url, api_key=self._api_key or None, timeout=30.0)
                self.mode = "hindsight"
            except Exception as exc:
                logger.warning("Failed to initialize Hindsight client (%s); using local fallback.", type(exc).__name__)
                self._sdk_cls = None
                self.client = None
                self.mode = "local-fallback"

    def _is_enabled(self):
        return bool(self.client or (self._sdk_cls and self._base_url))

    def _has_injected_mock(self):
        return self.client is not None and (self._sdk_cls is None or not isinstance(self.client, self._sdk_cls))

    async def _with_client(self, fn):
        if self._has_injected_mock():
            return await fn(self.client, is_mock=True)
        client = self._sdk_cls(base_url=self._base_url, api_key=self._api_key or None, timeout=30.0)
        try:
            return await fn(client, is_mock=False)
        finally:
            await client.aclose()

    def _run_sync(self, fn):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._with_client(fn))
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(lambda: asyncio.run(self._with_client(fn))).result()

    async def _ensure_bank_async(self, client, brand_id: str, bank: str, is_mock: bool = False):
        if bank in self._ensured_banks:
            return
        try:
            if is_mock:
                client.create_bank(
                    bank_id=bank,
                    name=f"Audience IQ · {brand_id}",
                    mission="Remember brand-specific audience preferences, measured post performance, campaign outcomes, feedback and changing patterns. Distinguish evidence from hypotheses; preserve uncertainty and contradictions.",
                )
            else:
                await client.acreate_bank(
                    bank_id=bank,
                    name=f"Audience IQ · {brand_id}",
                    mission="Remember brand-specific audience preferences, measured post performance, campaign outcomes, feedback and changing patterns. Distinguish evidence from hypotheses; preserve uncertainty and contradictions.",
                )
        except Exception:
            pass  # Bank may already exist; continue with retain.
        self._ensured_banks.add(bank)

    def check_connection(self):
        if not self._is_enabled():
            return self.mode
        try:
            async def _op(client, is_mock=False):
                return client.get_version() if is_mock else await client.aget_version()
            self._run_sync(_op)
            self.mode = "hindsight"
        except Exception as exc:
            logger.warning("Hindsight health check failed (%s); falling back to local mode.", type(exc).__name__)
            self.mode = "local-fallback"
        return self.mode

    def bank_id(self, brand_id: str) -> str:
        # Keep brand memories isolated by a stable, sanitized bank identifier.
        return "audience_iq_" + "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in brand_id)

    def _save_local(self, brand_id: str, content: str, kind: str, evidence: str, confidence: float, expires_at: str, external: bool):
        norm = " ".join(content.lower().split())
        src = "hindsight" if external else "local"
        with db() as c:
            # Idempotent: identical brand+kind+fact updates the existing row instead of inserting a duplicate.
            existing = next((r for r in c.execute("SELECT id,content FROM memories WHERE brand_id=? AND kind=?", (brand_id, kind)).fetchall()
                             if " ".join(r["content"].lower().split()) == norm), None)
            if existing:
                c.execute("UPDATE memories SET evidence=?,confidence=?,source=?,expires_at=?,created_at=CURRENT_TIMESTAMP WHERE id=?",
                          (evidence, confidence, src, expires_at, existing["id"]))
            else:
                c.execute("INSERT INTO memories(brand_id,kind,content,evidence,confidence,source,expires_at) VALUES(?,?,?,?,?,?,?)",
                          (brand_id, kind, content, evidence, confidence, src, expires_at))

    def _retain_payload(self, brand_id: str, content: str, kind: str, evidence: str, confidence: float, expires_at: str):
        norm = " ".join(content.lower().split())
        bank = self.bank_id(brand_id)
        enriched = f"[{kind}] {content}\nEvidence: {evidence}\nConfidence: {confidence:.2f}" + (f"\nExpiry: {expires_at}. Treat this as temporary and ignore after this date." if expires_at else "")
        doc_id = f"{kind}-{hashlib.sha256(norm.encode('utf-8')).hexdigest()[:16]}"
        meta = {"kind": kind, "confidence": f"{confidence:.2f}"}
        if expires_at:
            meta["expires_at"] = expires_at
        return bank, dict(
            bank_id=bank,
            content=enriched,
            context=evidence[:500] if evidence else None,
            document_id=doc_id,
            metadata=meta,
            tags=[kind],
            update_mode="replace",
        )

    def retain(self, brand_id: str, content: str, kind: str = "learning", evidence: str = "", confidence: float = .7, expires_at: str = None):
        external = False
        if self._is_enabled():
            try:
                bank, kwargs = self._retain_payload(brand_id, content, kind, evidence, confidence, expires_at)
                async def _op(client, is_mock=False):
                    await self._ensure_bank_async(client, brand_id, bank, is_mock=is_mock)
                    return client.retain(**kwargs) if is_mock else await client.aretain(**kwargs)
                self._run_sync(_op)
                self.mode = "hindsight"
                external = True
            except Exception as exc:
                logger.warning("Hindsight retain failed (%s); falling back to local mirror.", type(exc).__name__)
                self.mode = "local-fallback"
        self._save_local(brand_id, content, kind, evidence, confidence, expires_at, external)
        return external

    async def aretain(self, brand_id: str, content: str, kind: str = "learning", evidence: str = "", confidence: float = .7, expires_at: str = None):
        external = False
        if self._is_enabled():
            try:
                bank, kwargs = self._retain_payload(brand_id, content, kind, evidence, confidence, expires_at)
                async def _op(client, is_mock=False):
                    await self._ensure_bank_async(client, brand_id, bank, is_mock=is_mock)
                    return client.retain(**kwargs) if is_mock else await client.aretain(**kwargs)
                await self._with_client(_op)
                self.mode = "hindsight"
                external = True
            except Exception as exc:
                logger.warning("Hindsight retain failed (%s); falling back to local mirror.", type(exc).__name__)
                self.mode = "local-fallback"
        self._save_local(brand_id, content, kind, evidence, confidence, expires_at, external)
        return external

    def _local_recall(self, brand_id: str, query: str, limit: int, external_text: str):
        terms = [t.lower().strip(".,?!") for t in query.split() if len(t) > 3]
        with db() as c:
            rows = c.execute("SELECT * FROM memories WHERE brand_id=? AND kind != 'conversation_experience' AND (expires_at IS NULL OR date(expires_at) >= date('now')) ORDER BY id DESC LIMIT 80", (brand_id,)).fetchall()
        scored = []
        for row in rows:
            hay = (row["content"] + " " + row["evidence"] + " " + row["kind"]).lower()
            score = sum(1 for term in terms if term in hay)
            scored.append((score, row))
        scored.sort(key=lambda x: (x[0], x[1]["id"]), reverse=True)
        selected = [dict(r) for score, r in scored[:limit] if score > 0]
        if not selected:
            selected = [dict(r) for r in rows[:min(limit, len(rows))]]
        return {"items": selected, "hindsight_result": external_text, "mode": self.mode}

    def recall(self, brand_id: str, query: str, limit: int = 8):
        external_text = ""
        if self._is_enabled():
            try:
                async def _op(client, is_mock=False):
                    return client.recall(bank_id=self.bank_id(brand_id), query=query) if is_mock else await client.arecall(bank_id=self.bank_id(brand_id), query=query)
                result = self._run_sync(_op)
                external_text = "\n".join(getattr(item, "text", str(item)) for item in getattr(result, "results", []))
                self.mode = "hindsight"
            except Exception as exc:
                logger.warning("Hindsight recall failed (%s); using local mirror.", type(exc).__name__)
                self.mode = "local-fallback"
        return self._local_recall(brand_id, query, limit, external_text)

    async def arecall(self, brand_id: str, query: str, limit: int = 8):
        external_text = ""
        if self._is_enabled():
            try:
                async def _op(client, is_mock=False):
                    return client.recall(bank_id=self.bank_id(brand_id), query=query) if is_mock else await client.arecall(bank_id=self.bank_id(brand_id), query=query)
                result = await self._with_client(_op)
                external_text = "\n".join(getattr(item, "text", str(item)) for item in getattr(result, "results", []))
                self.mode = "hindsight"
            except Exception as exc:
                logger.warning("Hindsight recall failed (%s); using local mirror.", type(exc).__name__)
                self.mode = "local-fallback"
        return self._local_recall(brand_id, query, limit, external_text)

    def reflect(self, brand_id: str, query: str):
        if self._is_enabled():
            try:
                async def _op(client, is_mock=False):
                    return client.reflect(bank_id=self.bank_id(brand_id), query=query) if is_mock else await client.areflect(bank_id=self.bank_id(brand_id), query=query)
                answer = self._run_sync(_op)
                self.mode = "hindsight"
                return getattr(answer, "text", str(answer))
            except Exception as exc:
                logger.warning("Hindsight reflect failed (%s); using local mirror.", type(exc).__name__)
                self.mode = "local-fallback"
        recalled = self._local_recall(brand_id, query, 12, "")["items"]
        return "\n".join(f"- {x['content']} (confidence {x['confidence']:.0%}; evidence: {x['evidence']})" for x in recalled) or "No accumulated memory yet."

    async def areflect(self, brand_id: str, query: str):
        if self._is_enabled():
            try:
                async def _op(client, is_mock=False):
                    return client.reflect(bank_id=self.bank_id(brand_id), query=query) if is_mock else await client.areflect(bank_id=self.bank_id(brand_id), query=query)
                answer = await self._with_client(_op)
                self.mode = "hindsight"
                return getattr(answer, "text", str(answer))
            except Exception as exc:
                logger.warning("Hindsight reflect failed (%s); using local mirror.", type(exc).__name__)
                self.mode = "local-fallback"
        recalled = self._local_recall(brand_id, query, 12, "")["items"]
        return "\n".join(f"- {x['content']} (confidence {x['confidence']:.0%}; evidence: {x['evidence']})" for x in recalled) or "No accumulated memory yet."


memory = MemoryService()
