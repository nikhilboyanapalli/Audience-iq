import os
import csv, io, json, hashlib, logging
from datetime import datetime, timedelta, date
from importlib.util import find_spec
from typing import Optional
import httpx
from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from .db import db, init_db
from .seed import seed_if_empty
from .analytics import dashboard_data, build_insights
from .memory import memory
from .agents import SYSTEM, specialist_review
from .config import GROQ_API_KEY, GROQ_MODEL, GROQ_BASE_URL, BAND_WEBHOOK_URL

app = FastAPI(title="Audience IQ API", version="3.1.0", description="Memory-powered social media intelligence")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3000","http://127.0.0.1:3000",*[o.strip() for o in os.getenv("CORS_ORIGINS","").split(",") if o.strip()]], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


def dup_guard(brand_id, kind, raw_bytes, force=False):
    """Reject re-importing an identical file (prevents inflated analytics). Pass ?force=true to override."""
    digest = hashlib.sha256(raw_bytes).hexdigest()
    with db() as c:
        prev = c.execute("SELECT filename, created_at FROM imports WHERE brand_id=? AND kind=? AND sha256=?", (brand_id, kind, digest)).fetchone()
    if prev and not force:
        raise HTTPException(409, f"This exact file was already imported ({prev['filename']}, {prev['created_at']}). Re-importing would duplicate rows. Use force=true to import anyway.")
    return digest

def record_import(brand_id, kind, filename, digest):
    with db() as c:
        c.execute("INSERT INTO imports(brand_id,kind,filename,sha256) VALUES(?,?,?,?)", (brand_id, kind, filename, digest))

@app.on_event("startup")
def startup():
    init_db(); seed_if_empty()

class ChatRequest(BaseModel):
    brand_id: str
    message: str = Field(min_length=2, max_length=2000)

class FeedbackRequest(BaseModel):
    brand_id: str
    content: str = Field(min_length=5, max_length=2000)
    outcome: str = "user_feedback"
    category: str = "general"
    duration: str = "ongoing"
    expires_at: Optional[str] = None

class CampaignRequest(BaseModel):
    brand_id: str
    name: str = Field(min_length=2, max_length=120)
    goal: str = Field(default="", max_length=500)
    start_date: date
    end_date: date
    notes: str = Field(default="", max_length=2000)

class BrandRequest(BaseModel):
    id: str; name: str; category: str; audience: str; voice: str

@app.get("/api/health")
def health():
    memory_mode = memory.check_connection()
    return {"status":"ok","version":"3.1.0","memory_mode":memory_mode,"groq_configured":bool(GROQ_API_KEY),"llm_configured":bool(GROQ_API_KEY),"band_bridge_configured":bool(BAND_WEBHOOK_URL),"band_sdk_available":find_spec("band") is not None,"capabilities":{"customer_voice":True,"raw_comment_import":True,"campaign_autopsy":True,"typed_feedback":True,"meta_graph_api_connected":False}}

@app.get("/api/brands")
def brands():
    with db() as c: return [dict(r) for r in c.execute("SELECT * FROM brands ORDER BY name").fetchall()]

@app.post("/api/brands")
def create_brand(payload: BrandRequest):
    with db() as c:
        try: c.execute("INSERT INTO brands(id,name,category,audience,voice) VALUES(?,?,?,?,?)",(payload.id,payload.name,payload.category,payload.audience,payload.voice))
        except Exception as e: raise HTTPException(409, f"Could not create brand: {e}")
    return {"ok":True,"brand":payload.model_dump()}

@app.get("/api/dashboard/{brand_id}")
def dashboard(brand_id: str):
    data=dashboard_data(brand_id)
    if not data: raise HTTPException(404,"Brand not found")
    data["insights"]=build_insights(data)
    return data

@app.get("/api/memories/{brand_id}")
def memories(brand_id: str):
    with db() as c:
        if not c.execute("SELECT 1 FROM brands WHERE id=?",(brand_id,)).fetchone(): raise HTTPException(404,"Brand not found")
        rows=c.execute("SELECT * FROM memories WHERE brand_id=? AND kind != 'conversation_experience' AND (expires_at IS NULL OR date(expires_at) >= date('now')) ORDER BY id DESC LIMIT 40",(brand_id,)).fetchall()
    return {"mode":memory.mode,"items":[dict(r) for r in rows],"count":len(rows)}

@app.post("/api/learn/{brand_id}")
def learn(brand_id: str):
    data=dashboard_data(brand_id)
    if not data: raise HTTPException(404,"Brand not found")
    formats=data["formats"]; topics=data["topics"]; hours=data["hours"]
    statements=[]
    for row in formats[:3]:
        if row['posts'] >= 2:
            statements.append((f"{row['name']} posts average {row['rate']:.2f}% engagement across {row['posts']} posts.", row['posts']))
    for row in topics[:3]:
        if row['posts'] >= 2:
            statements.append((f"The topic '{row['name']}' averages {row['rate']:.2f}% engagement across {row['posts']} posts.", row['posts']))
    if hours:
        row=max(hours,key=lambda x:x['rate'])
        if row['posts'] >= 3:
            statements.append((f"The {row['hour']} publishing slot averages {row['rate']:.2f}% engagement across {row['posts']} posts; this is observational, not causal evidence.", row['posts']))
    if data.get('drift', {}).get('available'):
        for change in data['drift'].get('items', [])[:2]:
            statements.append((f"Recent content mix shift: {change['dimension']} '{change['name']}' is {change['direction']} by {abs(change['change_points'])} percentage points compared with the previous 30-day window. This is a mix signal, not proof of individual preference change.", data['drift']['current_posts']))
    learned=[]
    for statement, sample_n in statements:
        confidence = .9 if sample_n >= 12 else .75 if sample_n >= 5 else .55
        external=memory.retain(brand_id, statement, "performance_observation", f"Computed from {data['summary']['posts']} posts; sample size for this comparison: {sample_n}.", confidence)
        learned.append({"content":statement,"external_hindsight":external})
    return {"learned":learned,"mode":memory.mode}

@app.post("/api/upload/posts")
async def upload_posts(brand_id: str, file: UploadFile = File(...), force: bool = False):
    if not file.filename.lower().endswith(".csv"): raise HTTPException(400,"Upload a CSV file")
    raw_bytes = await file.read()
    if len(raw_bytes) > 5_000_000: raise HTTPException(413, "CSV exceeds the 5 MB upload limit")
    _digest = dup_guard(brand_id, "posts", raw_bytes, force)
    try: raw = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError: raise HTTPException(400, "CSV must be UTF-8 encoded")
    reader=csv.DictReader(io.StringIO(raw))
    required={"posted_at","format","topic","impressions","likes","comments","shares","saves"}
    if not reader.fieldnames or not required.issubset(set(reader.fieldnames)): raise HTTPException(400,"CSV needs: "+", ".join(sorted(required)))
    inserted=0
    with db() as c:
        if not c.execute("SELECT 1 FROM brands WHERE id=?",(brand_id,)).fetchone(): raise HTTPException(404,"Brand not found")
        for i,row in enumerate(reader):
            try:
                posted_at = row["posted_at"].strip()
                datetime.fromisoformat(posted_at.replace("Z", "+00:00"))
                if not row["format"].strip() or not row["topic"].strip(): raise ValueError("format and topic are required")
                values = [int(row[k]) for k in ["impressions", "likes", "comments", "shares", "saves"]]
                if any(value < 0 for value in values): raise ValueError("metrics cannot be negative")
                pid=row.get("id") or f"IMP-{brand_id[:3].upper()}-{datetime.utcnow().timestamp():.0f}-{i}"
                c.execute("INSERT INTO posts(id,brand_id,posted_at,platform,format,topic,caption,impressions,likes,comments,shares,saves,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (pid,brand_id,posted_at,row.get("platform","Instagram"),row["format"].strip(),row["topic"].strip(),row.get("caption",""),*values,"imported"))
                inserted+=1
            except Exception as e: raise HTTPException(400,f"Invalid CSV row {i+2}: {e}")
    await memory.aretain(brand_id,f"Imported {inserted} post records from {file.filename}.","data_ingestion",f"CSV import: {file.filename}",.95)
    record_import(brand_id, "posts", file.filename, _digest)
    return {"inserted":inserted,"source":"imported"}

@app.post("/api/upload/comments")
async def upload_comments(brand_id: str, file: UploadFile = File(...), force: bool = False):
    if not file.filename.lower().endswith(".csv"): raise HTTPException(400,"Upload a CSV file")
    raw_bytes = await file.read()
    if len(raw_bytes) > 5_000_000: raise HTTPException(413, "CSV exceeds the 5 MB upload limit")
    _digest = dup_guard(brand_id, "comments", raw_bytes, force)
    try: raw = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError: raise HTTPException(400, "CSV must be UTF-8 encoded")
    reader=csv.DictReader(io.StringIO(raw))
    required={"comment","sentiment","topic"}
    if not reader.fieldnames or not required.issubset(set(reader.fieldnames)): raise HTTPException(400,"CSV needs comment, sentiment, topic")
    with db() as c:
        if not c.execute("SELECT 1 FROM brands WHERE id=?",(brand_id,)).fetchone(): raise HTTPException(404,"Brand not found")
        rows=list(reader)
        for row in rows:
            sentiment=row["sentiment"].strip().lower()
            comment=row["comment"].strip()
            topic=row["topic"].strip()
            if sentiment not in {"positive","neutral","negative"}: raise HTTPException(400,"sentiment must be positive, neutral or negative")
            if not comment or not topic: raise HTTPException(400,"comment and topic cannot be empty")
            if len(comment) > 2000: raise HTTPException(400,"comments must be 2,000 characters or fewer")
            c.execute("INSERT INTO audience_comments(brand_id,comment,sentiment,topic,source) VALUES(?,?,?,?,?)",(brand_id,comment,sentiment,topic,"imported"))
    await memory.aretain(brand_id,f"Imported {len(rows)} audience comments. Topics: {', '.join(sorted(set(r['topic'] for r in rows)))}.","audience_feedback",f"CSV import: {file.filename}",.85)
    record_import(brand_id, "comments", file.filename, _digest)
    return {"inserted":len(rows),"source":"imported"}

@app.post("/api/upload/raw-comments")
async def upload_raw_comments(brand_id: str, file: UploadFile = File(...), force: bool = False):
    """Import raw customer comments and classify them with Groq or a transparent heuristic fallback."""
    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(400, "Upload a CSV file")
    raw_bytes = await file.read()
    if len(raw_bytes) > 5_000_000:
        raise HTTPException(413, "CSV exceeds the 5 MB upload limit")
    _digest = dup_guard(brand_id, "raw-comments", raw_bytes, force)
    try:
        reader = csv.DictReader(io.StringIO(raw_bytes.decode("utf-8-sig")))
    except UnicodeDecodeError:
        raise HTTPException(400, "CSV must be UTF-8 encoded")
    if not reader.fieldnames or "comment" not in reader.fieldnames:
        raise HTTPException(400, "CSV needs a comment column; optional columns: created_at, post_id")
    rows = list(reader)
    if not rows:
        raise HTTPException(400, "The comments CSV has no rows")
    if len(rows) > 10000:
        raise HTTPException(413, "Import is limited to 10,000 comments per file")
    with db() as c:
        if not c.execute("SELECT 1 FROM brands WHERE id=?", (brand_id,)).fetchone():
            raise HTTPException(404, "Brand not found")
    classified = []
    use_llm = bool(GROQ_API_KEY)
    for index, row in enumerate(rows):
        comment = (row.get("comment") or "").strip()
        if not comment or len(comment) > 2000:
            raise HTTPException(400, f"Invalid comment at row {index + 2}: text must be 1–2,000 characters")
        sentiment, topic, method, llm_ok = await classify_raw_comment(comment, use_llm=use_llm)
        if use_llm and not llm_ok:
            use_llm = False
        classified.append((comment, sentiment, topic, row.get("post_id") or None, row.get("created_at") or None, method))
    with db() as c:
        for comment, sentiment, topic, post_id, created_at, method in classified:
            if created_at:
                try:
                    datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                except ValueError:
                    raise HTTPException(400, f"Invalid created_at value: {created_at}")
                c.execute("INSERT INTO audience_comments(brand_id,post_id,comment,sentiment,topic,created_at,source) VALUES(?,?,?,?,?,?,?)",
                          (brand_id, post_id, comment, sentiment, topic, created_at, f"raw-import:{method}"))
            else:
                c.execute("INSERT INTO audience_comments(brand_id,post_id,comment,sentiment,topic,source) VALUES(?,?,?,?,?,?)",
                          (brand_id, post_id, comment, sentiment, topic, f"raw-import:{method}"))
    topics = sorted(set(x[2] for x in classified))
    await memory.aretain(brand_id, f"Imported and classified {len(classified)} raw customer comments. Recurring topics in this batch: {', '.join(topics)}.",
                  "audience_signal", f"Source file: {file.filename}; classification methods: {', '.join(sorted(set(x[5] for x in classified)))}", .65)
    record_import(brand_id, "raw-comments", file.filename, _digest)
    return {"inserted": len(classified), "topics": topics, "classification_methods": sorted(set(x[5] for x in classified)), "review_note": "Automated sentiment/topic labels are provisional. Review examples before treating them as business facts."}

async def classify_raw_comment(comment: str, use_llm: bool = True):
    if use_llm and GROQ_API_KEY:
        try:
            prompt = ("Classify this customer comment for a restaurant brand. Return ONLY valid JSON with "
                      "sentiment (positive|neutral|negative) and topic (short 1-4 word category). "
                      "Do not infer demographics or private traits. Comment: " + json.dumps(comment))
            result = await ask_groq(prompt)
            parsed = json.loads(result.strip().removeprefix("```json").removesuffix("```").strip())
            sentiment = str(parsed.get("sentiment", "neutral")).lower()
            topic = str(parsed.get("topic", "General feedback")).strip()[:80] or "General feedback"
            if sentiment not in {"positive", "neutral", "negative"}:
                sentiment = "neutral"
            return sentiment, topic, "groq", True
        except Exception as exc:
            logging.warning("LLM raw comment classification failed; falling back to keyword heuristic: %s", type(exc).__name__)
            llm_ok = False
    else:
        llm_ok = False
    text = comment.lower()
    positive = {"love", "great", "excellent", "amazing", "delicious", "thank", "awesome", "best", "friendly", "fresh"}
    negative = {"bad", "poor", "slow", "wait", "expensive", "overpriced", "cold", "rude", "disappointed", "wrong", "late"}
    sentiment = "positive" if any(w in text for w in positive) else "negative" if any(w in text for w in negative) else "neutral"
    topic_map = {
        "pricing": ["price", "expensive", "cheap", "afford", "cost", "overpriced"],
        "service and wait time": ["wait", "slow", "service", "staff", "rude"],
        "menu and dietary options": ["vegan", "vegetarian", "menu", "gluten", "dish", "food"],
        "location requests": ["branch", "location", "open in", "area", "kondapur", "madhapur"],
        "quality and taste": ["taste", "delicious", "cold", "fresh", "quality"],
    }
    topic = next((name for name, words in topic_map.items() if any(word in text for word in words)), "General feedback")
    return sentiment, topic, "keyword-heuristic", llm_ok

@app.post("/api/upload/competitors")
async def upload_competitors(brand_id: str, file: UploadFile = File(...), force: bool = False):
    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(400, "Upload a CSV file")
    try:
        raw_bytes = await file.read()
        if len(raw_bytes) > 5_000_000:
            raise HTTPException(413, "CSV exceeds the 5 MB upload limit")
        _digest = dup_guard(brand_id, "competitors", raw_bytes, force)
        reader = csv.DictReader(io.StringIO(raw_bytes.decode("utf-8-sig")))
        required = {"competitor", "posted_at", "format", "topic", "impressions", "engagements"}
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise HTTPException(400, "CSV needs: " + ", ".join(sorted(required)))
        rows = list(reader)
        if not rows:
            raise HTTPException(400, "The competitor CSV has no rows")
        with db() as c:
            if not c.execute("SELECT 1 FROM brands WHERE id=?", (brand_id,)).fetchone():
                raise HTTPException(404, "Brand not found")
            for index, row in enumerate(rows):
                try:
                    impressions = int(row["impressions"])
                    engagements = int(row["engagements"])
                    if impressions < 0 or engagements < 0:
                        raise ValueError("impressions and engagements cannot be negative")
                    datetime.fromisoformat(row["posted_at"].replace("Z", "+00:00"))
                    if not row["competitor"].strip():
                        raise ValueError("competitor name is empty")
                    c.execute(
                        "INSERT INTO competitor_posts(brand_id,competitor,posted_at,format,topic,impressions,engagements) VALUES(?,?,?,?,?,?,?)",
                        (brand_id, row["competitor"].strip(), row["posted_at"], row["format"], row["topic"], impressions, engagements),
                    )
                except Exception as exc:
                    raise HTTPException(400, f"Invalid competitor CSV row {index + 2}: {exc}")
    except UnicodeDecodeError:
        raise HTTPException(400, "CSV must be UTF-8 encoded")
    await memory.aretain(brand_id, f"Imported {len(rows)} competitor benchmark posts from {file.filename}.", "competitor_benchmark", f"User-provided competitor CSV: {file.filename}", .9)
    record_import(brand_id, "competitors", file.filename, _digest)
    return {"inserted": len(rows), "source": "imported", "note": "Competitor data is user-provided and is not independently verified."}


@app.get("/api/forecast/{brand_id}")
def forecast(brand_id: str):
    data = dashboard_data(brand_id)
    if not data:
        raise HTTPException(404, "Brand not found")
    return {"brand": data["brand"]["name"], "forecasts": data["forecasts"], "disclaimer": "Historical averages and approximate uncertainty ranges, not a guarantee of future performance."}


async def ask_groq(prompt: str):
    if not GROQ_API_KEY: return None
    async with httpx.AsyncClient(timeout=45) as client:
        response=await client.post(f"{GROQ_BASE_URL.rstrip('/')}/chat/completions",headers={"Authorization":f"Bearer {GROQ_API_KEY}"},json={"model":GROQ_MODEL,"temperature":0.35,"messages":[{"role":"system","content":SYSTEM},{"role":"user","content":prompt}]})
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"]

def _clip(text, n=240):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n-1] + "…"

def offline_answer(data, recalled, question, reflection=""):
    formats=data["formats"]; topics=data["topics"]; hours=data["hours"]
    brand=data["brand"]
    out=[f"## A read on {brand['name']}\n",f"I analysed **{data['summary']['posts']} posts** with **{data['summary']['avg_engagement_rate']:.2f}% average engagement rate**. These are dataset-level observations, not guarantees of future performance.\n"]
    if formats:
        out.append(f"**Format signal:** {formats[0]['name']} currently leads at {formats[0]['rate']:.2f}% average engagement ({formats[0]['posts']} posts).")
    if topics:
        out.append(f"**Topic signal:** {topics[0]['name']} is the strongest topic in this sample at {topics[0]['rate']:.2f}% ({topics[0]['posts']} posts).")
    if hours:
        h=max(hours,key=lambda x:x['rate']); out.append(f"**Timing hypothesis:** {h['hour']} has the highest observed average ({h['rate']:.2f}%, {h['posts']} posts). Test this against other time slots before treating it as a rule.")
    if recalled["items"] or recalled.get("hindsight_result"):
        out.append("\n### What the brand memory adds")
        for m in recalled["items"][:4]: out.append(f"- {_clip(m['content'])} *(memory #{m.get('id','')}, {m['kind']}, {m['confidence']:.0%})*")
        if recalled.get("hindsight_result"):
            out.append("\n**Hindsight recall:** " + _clip(recalled["hindsight_result"], 600))
        if reflection and reflection != "No accumulated memory yet." and recalled.get("mode") == "hindsight":
            out.append("\n**Hindsight reflection:** " + _clip(reflection, 600))
    else: out.append("\nI don't have enough retained brand-specific learning yet. Use **Run learning pass** after reviewing the dataset to retain the current patterns.")
    out.append("\n### Suggested next move\nBuild one small experiment around the strongest format/topic combination, keep the publishing time as a test variable, and compare results against the brand's own baseline. Avoid changing several variables at once.")
    out.append("\n*Offline strategist mode: add a Groq API key for generated natural-language analysis. The metrics and memory retrieval above remain computed locally.*")
    return "\n\n".join(out)

@app.post("/api/chat")
async def chat(req: ChatRequest):
    data=dashboard_data(req.brand_id)
    if not data: raise HTTPException(404,"Brand not found")
    recalled=await memory.arecall(req.brand_id,req.message,10)
    reflection=await memory.areflect(req.brand_id,req.message) if (recalled["items"] or memory.mode == "hindsight") else "No accumulated memory yet."
    voice_context=customer_voice(req.brand_id)
    with db() as c:
        recent_campaigns=[dict(r) for r in c.execute("SELECT * FROM campaigns WHERE brand_id=? ORDER BY start_date DESC LIMIT 5", (req.brand_id,)).fetchall()]
        for campaign in recent_campaigns:
            review=c.execute("SELECT summary_json FROM campaign_reviews WHERE campaign_id=? ORDER BY id DESC LIMIT 1", (campaign["id"],)).fetchone()
            campaign["latest_review"]=json.loads(review["summary_json"]) if review else None
    agent_trace=specialist_review(data,recalled,req.message)
    prompt=f"CURRENT DATE\n{date.today().isoformat()}\nTreat any temporary constraint whose expiry is before the current date as expired and do not use it as a current rule.\n\nBRAND PROFILE\n{json.dumps(data['brand'])}\n\nCOMPUTED ANALYTICS\n{json.dumps(data['summary'])}\nFormats: {json.dumps(data['formats'])}\nTopics: {json.dumps(data['topics'])}\nHours: {json.dumps(data['hours'])}\nAudience themes: {json.dumps(data['sentiment_topics'])}\nCustomer voice opportunities: {json.dumps(voice_context.get('opportunities', []))}\nRepresentative comment examples (treat as qualitative, not a survey): {json.dumps([x for t in voice_context.get('themes', []) for x in t.get('examples', [])][:12])}\nRecent campaign reviews: {json.dumps(recent_campaigns)}\nHuman feedback and constraints: {json.dumps(voice_context.get('human_feedback', []))}\n\nRECALLED MEMORY (LOCAL MIRROR)\n{json.dumps(recalled['items'])}\n\nHINDSIGHT RECALL RESULTS\n{recalled.get('hindsight_result', '')}\n\nHINDSIGHT REFLECTION\n{reflection}\n\nUSER QUESTION\n{req.message}\n\nProvide a concise, specific strategy with evidence, limitations and one next experiment."
    answer=None; mode="offline"
    if GROQ_API_KEY:
        try:
            answer=await ask_groq(prompt)
            mode="groq"
        except Exception as e:
            logging.warning("LLM chat request failed (%s); falling back to offline strategist.", type(e).__name__)
            mode="offline-fallback"
            answer="*Live LLM provider was unavailable; showing the evidence-grounded offline strategist analysis.*\n\n"+offline_answer(data,recalled,req.message,reflection)
    if not answer: answer=offline_answer(data,recalled,req.message,reflection)
    with db() as c:
        c.execute("INSERT INTO conversations(brand_id,role,content) VALUES(?,?,?)",(req.brand_id,"user",req.message))
        c.execute("INSERT INTO conversations(brand_id,role,content) VALUES(?,?,?)",(req.brand_id,"assistant",answer))
    # Transcripts stay in `conversations` only; they are never retained as semantic memory (3.0 feedback-loop bug).
    return {"answer":answer,"mode":mode,"memory_mode":memory.mode,"recalled":[{"id":m.get("id"),"kind":m["kind"],"content":m["content"][:300]} for m in recalled["items"]],"reflection":reflection,"agents":agent_trace}

@app.post("/api/feedback")
def feedback(req: FeedbackRequest):
    if req.duration not in {"ongoing", "temporary"}:
        raise HTTPException(400, "duration must be ongoing or temporary")
    if req.expires_at:
        try: datetime.fromisoformat(req.expires_at.replace("Z", "+00:00"))
        except ValueError: raise HTTPException(400, "expires_at must be ISO-8601")
    with db() as c:
        if not c.execute("SELECT 1 FROM brands WHERE id=?",(req.brand_id,)).fetchone(): raise HTTPException(404,"Brand not found")
        c.execute("INSERT INTO brand_feedback(brand_id,category,duration,content,outcome,expires_at) VALUES(?,?,?,?,?,?)",
                  (req.brand_id, req.category[:60], req.duration, req.content, req.outcome, req.expires_at))
    memory_text = f"{req.category} ({req.duration}): {req.content}"
    evidence = f"Human-provided feedback; outcome={req.outcome}; expires_at={req.expires_at or 'not specified'}"
    external=memory.retain(req.brand_id,memory_text,"human_feedback" if req.duration == "ongoing" else "temporary_constraint",evidence,.9,req.expires_at if req.duration == "temporary" else None)
    return {"ok":True,"external_hindsight":external,"mode":memory.mode,"duration":req.duration}

@app.get("/api/customer-voice/{brand_id}")
def customer_voice(brand_id: str):
    with db() as c:
        if not c.execute("SELECT 1 FROM brands WHERE id=?", (brand_id,)).fetchone():
            raise HTTPException(404, "Brand not found")
        rows = [dict(r) for r in c.execute("SELECT id,comment,sentiment,topic,created_at,source FROM audience_comments WHERE brand_id=? ORDER BY created_at DESC", (brand_id,)).fetchall()]
        feedback_rows = [dict(r) for r in c.execute("SELECT category,duration,content,outcome,expires_at,created_at FROM brand_feedback WHERE brand_id=? AND (expires_at IS NULL OR date(expires_at) >= date('now')) ORDER BY created_at DESC LIMIT 30", (brand_id,)).fetchall()]
    grouped = {}
    for row in rows:
        key = row["topic"] or "General feedback"
        item = grouped.setdefault(key, {"topic": key, "total": 0, "positive": 0, "neutral": 0, "negative": 0, "examples": [], "_seen": set()})
        item["total"] += 1
        item[row["sentiment"] if row["sentiment"] in {"positive", "neutral", "negative"} else "neutral"] += 1
        norm = " ".join(row["comment"].lower().split())
        item.setdefault("_counts", {}); item["_counts"][norm] = item["_counts"].get(norm, 0) + 1
        if norm not in item["_seen"] and len(item["examples"]) < 3:
            item["_seen"].add(norm)
            item["examples"].append({"comment": row["comment"], "sentiment": row["sentiment"], "created_at": row["created_at"]})
    for g in grouped.values():
        g["distinct_comments"] = len(g.pop("_counts", {})); g.pop("_seen", None)
    themes = sorted(grouped.values(), key=lambda x: x["total"], reverse=True)
    opportunities = []
    for theme in themes:
        if theme["negative"] > 0:
            opportunities.append({"kind": "friction", "topic": theme["topic"], "count": theme["negative"], "suggestion": f"Review the recurring customer friction around {theme['topic'].lower()} before promoting it further."})
        if theme["positive"] >= 2:
            opportunities.append({"kind": "demand", "topic": theme["topic"], "count": theme["positive"], "suggestion": f"Consider a campaign that builds on positive customer interest in {theme['topic'].lower()}."})
    return {"total": len(rows), "sentiment": {k: sum(1 for r in rows if r["sentiment"] == k) for k in ["positive", "neutral", "negative"]},
            "themes": themes, "opportunities": opportunities[:10], "human_feedback": feedback_rows,
            "classification_note": "Sentiment/topic labels are imported or machine-assisted and should be reviewed; comment volume is not a representative survey."}

@app.post("/api/campaigns")
def create_campaign(req: CampaignRequest):
    if req.end_date < req.start_date:
        raise HTTPException(400, "end_date must be on or after start_date")
    with db() as c:
        if not c.execute("SELECT 1 FROM brands WHERE id=?", (req.brand_id,)).fetchone():
            raise HTTPException(404, "Brand not found")
        cur = c.execute("INSERT INTO campaigns(brand_id,name,goal,start_date,end_date,notes) VALUES(?,?,?,?,?,?)",
                        (req.brand_id, req.name, req.goal, req.start_date.isoformat(), req.end_date.isoformat(), req.notes))
        campaign_id = cur.lastrowid
    return {"ok": True, "campaign_id": campaign_id}

@app.get("/api/campaigns/{brand_id}")
def list_campaigns(brand_id: str):
    with db() as c:
        if not c.execute("SELECT 1 FROM brands WHERE id=?", (brand_id,)).fetchone():
            raise HTTPException(404, "Brand not found")
        rows = [dict(r) for r in c.execute("SELECT * FROM campaigns WHERE brand_id=? ORDER BY start_date DESC", (brand_id,)).fetchall()]
        for row in rows:
            review = c.execute("SELECT summary_json,created_at FROM campaign_reviews WHERE campaign_id=? ORDER BY id DESC LIMIT 1", (row["id"],)).fetchone()
            row["latest_review"] = json.loads(review["summary_json"]) if review else None
            row["reviewed_at"] = review["created_at"] if review else None
    return {"items": rows, "count": len(rows)}

@app.post("/api/campaigns/{campaign_id}/autopsy")
def campaign_autopsy(campaign_id: int):
    with db() as c:
        campaign = c.execute("SELECT * FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
        if not campaign:
            raise HTTPException(404, "Campaign not found")
        campaign = dict(campaign)
        start = date.fromisoformat(campaign["start_date"])
        end = date.fromisoformat(campaign["end_date"])
        duration = max(1, (end - start).days + 1)
        baseline_start = start - timedelta(days=duration)
        active_posts = [dict(r) for r in c.execute("SELECT * FROM posts WHERE brand_id=? AND date(posted_at) BETWEEN ? AND ?", (campaign["brand_id"], start.isoformat(), end.isoformat())).fetchall()]
        baseline_posts = [dict(r) for r in c.execute("SELECT * FROM posts WHERE brand_id=? AND date(posted_at) BETWEEN ? AND ?", (campaign["brand_id"], baseline_start.isoformat(), (start - timedelta(days=1)).isoformat())).fetchall()]
        comments = [dict(r) for r in c.execute("SELECT sentiment,topic,comment FROM audience_comments WHERE brand_id=? AND date(created_at) BETWEEN ? AND ?", (campaign["brand_id"], start.isoformat(), end.isoformat())).fetchall()]
    from .analytics import post_metrics
    def summarize(posts):
        enriched = [(p, post_metrics(p)) for p in posts]
        rates = [metrics["engagement_rate"] for _, metrics in enriched]
        format_totals = {}
        for post, metrics in enriched:
            format_totals.setdefault(post["format"], []).append(metrics["engagement_rate"])
        top_formats = sorted(format_totals, key=lambda f: sum(format_totals[f]) / len(format_totals[f]), reverse=True)[:3]
        return {"posts": len(posts), "impressions": sum(p["impressions"] for p in posts), "engagements": sum(metrics["engagements"] for _, metrics in enriched),
                "avg_engagement_rate": round(sum(rates)/len(rates), 2) if rates else 0,
                "top_formats": top_formats}
    during, baseline = summarize(active_posts), summarize(baseline_posts)
    delta = round(during["avg_engagement_rate"] - baseline["avg_engagement_rate"], 2) if active_posts and baseline_posts else None
    topic_counts = {}
    for comment in comments:
        topic_counts.setdefault(comment["topic"], {"total": 0, "positive": 0, "neutral": 0, "negative": 0})
        topic_counts[comment["topic"]]["total"] += 1
        topic_counts[comment["topic"]][comment["sentiment"] if comment["sentiment"] in {"positive", "neutral", "negative"} else "neutral"] += 1
    review = {"campaign": campaign["name"], "goal": campaign["goal"], "window": {"start": campaign["start_date"], "end": campaign["end_date"]},
              "during": during, "baseline": baseline, "engagement_rate_delta_pp": delta,
              "audience_themes": sorted([{"topic": k, **v} for k,v in topic_counts.items()], key=lambda x:x["total"], reverse=True),
              "limitations": ["A before/after comparison is descriptive, not causal.", "A baseline is shown only when comparable pre-campaign posts exist.", "Comment themes reflect uploaded comments, not a representative survey."],
              "next_steps": []}
    if delta is not None:
        review["next_steps"].append("Inspect the posts and variables that differed; do not attribute the change to the campaign alone.")
    else:
        review["next_steps"].append("Import comparable pre-campaign posts to establish a baseline before interpreting campaign impact.")
    if review["audience_themes"]:
        review["next_steps"].append(f"Review customer feedback about {review['audience_themes'][0]['topic']} when planning the next campaign.")
    with db() as c:
        c.execute("INSERT INTO campaign_reviews(campaign_id,brand_id,summary_json) VALUES(?,?,?)", (campaign_id, campaign["brand_id"], json.dumps(review)))
        c.execute("UPDATE campaigns SET status='reviewed' WHERE id=?", (campaign_id,))
    memory.retain(campaign["brand_id"], f"Campaign autopsy: {campaign['name']}. During-window average engagement was {during['avg_engagement_rate']}% across {during['posts']} posts; baseline was {baseline['avg_engagement_rate']}% across {baseline['posts']} posts. Difference: {delta if delta is not None else 'not calculable'}. Customer themes: {', '.join(x['topic'] for x in review['audience_themes'][:5]) or 'none available'}.",
                  "campaign_outcome", f"Computed from posts dated {campaign['start_date']} to {campaign['end_date']}; baseline {baseline_start.isoformat()} to {(start - timedelta(days=1)).isoformat()}. Review limitations: {' '.join(review['limitations'])}", .7 if during["posts"] >= 5 else .5)
    return review


@app.get("/api/plan/{brand_id}")
def plan(brand_id: str):
    data = dashboard_data(brand_id)
    if not data:
        raise HTTPException(404, "Brand not found")
    fmt = data["formats"][0] if data["formats"] else {"name": "Carousel", "rate": 0, "posts": 0}
    topic = data["topics"][0] if data["topics"] else {"name": "Audience Q&A", "rate": 0, "posts": 0}
    second = data["topics"][1] if len(data["topics"]) > 1 else topic
    drift_items = data.get("drift", {}).get("items", [])
    rising_topic = next((item["name"] for item in drift_items if item["dimension"] == "topic" and item["direction"] == "rising"), None)
    rising_format = next((item["name"] for item in drift_items if item["dimension"] == "format" and item["direction"] == "rising"), None)
    recalled = memory.recall(brand_id, "recent campaign outcomes audience preferences customer requests business constraints content formats topics and brand directives", 5)
    memory_note = recalled["items"][0]["content"] if recalled["items"] else "No prior conversation or campaign memory is available yet."
    voice_context = customer_voice(brand_id)
    leading_demand = next((x for x in voice_context.get("opportunities", []) if x["kind"] == "demand"), None)
    leading_friction = next((x for x in voice_context.get("opportunities", []) if x["kind"] == "friction"), None)
    evidence = f"Current dataset: {fmt['name']} averages {fmt['rate']:.2f}% across {fmt['posts']} posts; {topic['name']} averages {topic['rate']:.2f}% across {topic['posts']} posts."
    items = [
        ("Monday", "Community question", topic["name"], "Ask one specific question that invites useful local recommendations.", "Conversation starter", "medium"),
        ("Tuesday", fmt["name"], topic["name"], f"Create a concise {topic['name'].lower()} story using the leading historical format.", "Repeat a measured signal", "strong" if fmt["posts"] >= 12 and topic["posts"] >= 12 else "moderate"),
        ("Wednesday", "Customer-requested guide", leading_demand["topic"] if leading_demand else second["name"], (f"Build a useful guide around the recurring customer interest in {leading_demand['topic'].lower()}." if leading_demand else "Build a practical carousel or guide people can return to."), "Saves and shares", "moderate"),
        ("Thursday", "Resolve a customer friction", leading_friction["topic"] if leading_friction else "Community feedback", (f"Acknowledge and investigate recurring feedback about {leading_friction['topic'].lower()}; do not promise an operational change without owner approval." if leading_friction else "Respond to a recurring question or concern found in the comments."), "Trust and relevance", "medium"),
        ("Friday", "Feature story", rising_topic or topic["name"], "Show a real example, add context and invite one focused response.", "Topic relevance", "moderate"),
        ("Saturday", rising_format or "Controlled experiment", rising_topic or second["name"], "Test one new format or rising topic while keeping the other variables stable.", "Test a changing signal", "early"),
        ("Sunday", "Weekly recap", "Best community moments", "Summarise the most useful community moments and ask what to cover next.", "Feedback loop", "medium"),
    ]
    return {
        "brand": data["brand"]["name"],
        "basis": evidence + (f" Recent mix shift: {rising_topic or rising_format} is gaining share." if rising_topic or rising_format else " No large recent content-mix shift was detected."),
        "memory_context": memory_note,
        "audience_opportunity": leading_demand or leading_friction,
        "items": [{"day": day, "format": content_format, "topic": content_topic, "brief": brief, "goal": goal, "confidence": confidence, "evidence": evidence} for day, content_format, content_topic, brief, goal, confidence in items],
        "experiment": {
            "hypothesis": f"A {rising_format or fmt['name']} post about {rising_topic or topic['name']} may outperform the brand's baseline.",
            "success_metric": "Engagement rate by impressions, plus saves and shares per impression.",
            "control": "Change one major variable at a time and compare with similar historical posts.",
            "caveat": "This is a testable hypothesis, not a promised result.",
        },
    }

@app.post("/api/band/dispatch")
async def band_dispatch(payload: dict):
    if not BAND_WEBHOOK_URL: return {"configured":False,"message":"BAND bridge is not configured. Use band/README.md to connect your BAND room/webhook."}
    async with httpx.AsyncClient(timeout=15) as client:
        r=await client.post(BAND_WEBHOOK_URL,json=payload); r.raise_for_status()
    return {"configured":True,"status":"sent"}
