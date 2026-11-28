"""Cek tiap penyedia AI satu per satu dengan kunci dari .env. Tidak mencetak kunci.

Pakai: python -m scripts.check_ai
"""
import asyncio
import time

from app.config import load_settings
from app.services.ai import build_llm
from app.services.llm_providers import FallbackLLM


async def main() -> int:
    s = load_settings()
    s = s.model_copy(update={"ai_provider": "orchestrated"})
    llm = build_llm(s)
    if not isinstance(llm, FallbackLLM):
        print("Tidak ada kunci API yang terisi (NIM_API_KEY / GEMINI_API_KEY / GROQ_API_KEY).")
        return 1
    bad = 0
    for slot in llm.slots:
        t0 = time.perf_counter()
        try:
            text = await slot.llm.complete("Jawab satu kalimat bahasa Indonesia.", "Sebutkan hari pertama dalam seminggu.", 60)
            print(f"OK    {slot.name:45s} {time.perf_counter() - t0:5.1f}s  {text[:70]!r}")
        except Exception as exc:
            bad += 1
            print(f"GAGAL {slot.name:45s} {type(exc).__name__}: {getattr(exc, 'reason', exc)}")
    print(f"\n{len(llm.slots) - bad}/{len(llm.slots)} penyedia berfungsi")
    return 1 if bad == len(llm.slots) else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
