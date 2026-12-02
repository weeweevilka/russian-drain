import csv
import io
import os
from pathlib import Path
from typing import List
import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

API_BASE = "https://api.checknumber.ai"
API_KEY = os.environ.get("CHECKNUMBER_API_KEY", "").strip()
ROOT_DIR = Path(__file__).resolve().parent.parent

app = FastAPI(title="Russian Drain INC — CheckNumber API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class BatchRequest(BaseModel):
    phones: List[str]
    task_type: str = "tg_active"


def get_headers():
    if not API_KEY:
        raise HTTPException(status_code=500, detail="Не задан CHECKNUMBER_API_KEY в Environment Variables")
    return {"X-API-Key": API_KEY}


@app.get("/")
async def serve_index():
    return FileResponse(ROOT_DIR / "index.html")


@app.post("/api/check-batch")
async def create_batch_task(payload: BatchRequest):
    phones = [p.strip() for p in payload.phones if p.strip()]
    if not phones:
        raise HTTPException(status_code=400, detail="Список номеров пуст")

    file_bytes = ("\n".join(phones)).encode("utf-8")

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            f"{API_BASE}/v1/tasks",
            headers=get_headers(),
            files={"file": ("numbers.txt", file_bytes, "text/plain")},
            data={"task_type": payload.task_type},
        )

    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=resp.text)

    data = resp.json()
    task_id = data.get("task_id") or data.get("data", {}).get("task_id")
    return {"task_id": task_id, "submitted": len(phones), "raw": data}


@app.get("/api/check-batch/{task_id}")
async def poll_batch_task(task_id: str):
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            f"{API_BASE}/v1/gettasks",
            headers=get_headers(),
            data={"task_id": task_id},
        )

        if resp.status_code != 200:
            raise HTTPException(status_code=resp.status_code, detail=resp.text)

        data = resp.json()
        payload = data.get("data", data) if isinstance(data, dict) else {}
        status = str(payload.get("status", "")).lower()
        result_url = payload.get("result_url")

        if status != "exported" or not result_url:
            return {"ready": False, "status": status or "processing", "raw": data}

        file_resp = await client.get(result_url)
        if file_resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Не удалось скачать файл результата")

    text = file_resp.content.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))

    alive = []
    blacklist = []

    for row in reader:
        norm = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        phone = norm.get("number") or norm.get("phone") or ""
        if not phone:
            continue
        if not phone.startswith("+"):
            phone = "+" + phone

        activated = norm.get("activated", "").lower()
        if activated not in ("yes", "true", "1", "active"):
            blacklist.append(phone)
            continue

        username = norm.get("username", "").lstrip("@")
        lastseen = norm.get("lastseen") or norm.get("last online time") or "скрыто"
        activedays = norm.get("activedays") or norm.get("active days") or ""

        user_part = f"@{username} (https://t.me/{username})" if username else "нет юза"
        status_part = f"{lastseen} ({activedays})" if activedays and activedays not in lastseen else lastseen
        line = f"{phone} - {user_part} - {status_part}"

        alive.append({
            "phone": phone,
            "username": username or None,
            "link": f"https://t.me/{username}" if username else None,
            "lastseen": lastseen,
            "activedays": activedays,
            "line": line,
        })

    return {
        "ready": True,
        "status": "exported",
        "stats": {"alive": len(alive), "blacklist": len(blacklist)},
        "alive": alive,
        "blacklist": blacklist,
    }
