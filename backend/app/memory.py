import hashlib
import logging
from .db import db
from .config import HINDSIGHT_BASE_URL, HINDSIGHT_API_KEY

logger = logging.getLogger(__name__)


class MemoryService:
    """Hindsight-first memory adapter with a durable SQLite fallback for offline demos."""
    def __init__(self):
        self.client = None
        self.mode = "local"
        self._ensured_banks = set()
        if HINDSIGHT_BASE_URL:
            try:
                from hindsight_client import Hindsight
                kwargs = {"base_url": HINDSIGHT_BASE_URL.rstrip("/"), "timeout": 15.0}
                if HINDSIGHT_API_KEY:
                    kwargs["api_key"] = HINDSIGHT_API_KEY
                self.client = Hindsight(**kwargs)
                self.mode = "hindsight"
            except Exception as exc:
                logger.warning("Failed to initialize Hindsight client (%s); using local fallback.", type(exc).__name__)
                self.client = None
                self.mode = "local-fallback"

    def check_connection(self):
        if not self.client:
            return self.mode
        try:
            self.client.get_version()
            self.mode = "hindsight"
        except Exception as exc:
            logger.warning("Hindsight health check failed (%s); falling back to local mode.", type(exc).__name__)
            self.mode = "local-fallback"
        return self.mode

    def bank_id(self, brand_id: str) -> str:
        # Keep brand memories isolated by a stable, sanitized bank identifier.
        return "audience_iq_" + "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in brand_id)

    def _ensure_bank(self, brand_id: str, bank: str):
        if bank in self._ensured_banks:
            return
        try:
            self.client.create_bank(
                bank_id=bank,
                name=f"Audience IQ · {brand_id}",
                mission="Remember brand-specific audience preferences, measured post performance, campaign outcomes, feedback and changing patterns. Distinguish evidence from hypotheses; preserve uncertainty and contradictions.",
            )
        except Exception:
            pass  # Bank may already exist; continue with retain.
        self._ensured_banks.add(bank)

    def retain(self, brand_id: str, content: str, kind: str = "learning", evidence: str = "", confidence: float = .7, expires_at: str = None):
        norm = " ".join(content.lower().split())
        external = False
        if self.client:
            try:
                bank = self.bank_id(brand_id)
                self._ensure_bank(brand_id, bank)
                enriched = f"[{kind}] {content}\nEvidence: {evidence}\nConfidence: {confidence:.2f}" + (f"\nExpiry: {expires_at}. Treat this as temporary and ignore after this date." if expires_at else "")
                doc_id = f"{kind}-{hashlib.sha256(norm.encode('utf-8')).hexdigest()[:16]}"
                meta = {"kind": kind, "confidence": f"{confidence:.2f}"}
                if expires_at:
                    meta["expires_at"] = expires_at
                self.client.retain(
                    bank_id=bank,
                    content=enriched,
                    context=evidence[:500] if evidence else None,
                    document_id=doc_id,
                    metadata=meta,
                    tags=[kind],
                    update_mode="replace",
                )
                self.mode = "hindsight"
                external = True
            except Exception as exc:
                logger.warning("Hindsight retain failed (%s); falling back to local mirror.", type(exc).__name__)
                self.mode = "local-fallback"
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
        return external

    def recall(self, brand_id: str, query: str, limit: int = 8):
        external_text = ""
        if self.client:
            try:
                result = self.client.recall(bank_id=self.bank_id(brand_id), query=query)
                external_text = "\n".join(getattr(item, "text", str(item)) for item in getattr(result, "results", []))
                self.mode = "hindsight"
            except Exception as exc:
                logger.warning("Hindsight recall failed (%s); using local mirror.", type(exc).__name__)
                self.mode = "local-fallback"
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

    def reflect(self, brand_id: str, query: str):
        if self.client:
            try:
                answer = self.client.reflect(bank_id=self.bank_id(brand_id), query=query)
                self.mode = "hindsight"
                return getattr(answer, "text", str(answer))
            except Exception as exc:
                logger.warning("Hindsight reflect failed (%s); using local mirror.", type(exc).__name__)
                self.mode = "local-fallback"
        recalled = self.recall(brand_id, query, 12)["items"]
        return "\n".join(f"- {x['content']} (confidence {x['confidence']:.0%}; evidence: {x['evidence']})" for x in recalled) or "No accumulated memory yet."

memory = MemoryService()
