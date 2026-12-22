#!/usr/bin/env python3
import httpx, os, asyncio

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")

async def test_groq():
    url = "https://api.groq.com/openai/v1/chat/completions"
    payload = {
        "model": "openai/gpt-oss-120b",
        "messages": [{"role": "user", "content": "Hello, write a short poem about code review."}],
        "temperature": 0.2,
        "max_tokens": 100
    }
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(url, headers={"Authorization": f"Bearer {GROQ_API_KEY}"}, json=payload)
            print(f"Groq status: {r.status_code}")
            if r.status_code == 200:
                data = r.json()
                print(f"Response: {data['choices'][0]['message']['content']}")
            else:
                print(f"Error: {r.text[:200]}")
    except Exception as e:
        print(f"Groq error: {type(e).__name__}: {e}")

asyncio.run(test_groq())