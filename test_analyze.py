#!/usr/bin/env python3
import httpx, asyncio, json

async def test_analyze():
    async with httpx.AsyncClient(timeout=60.0) as client:
        payload = {
            "filename": "test_buggy.py",
            "language": "python",
            "content": "def process(value):\n    if value == None:\n        return True\n    return False\n"
        }
        r = await client.post('http://127.0.0.1:9000/analyze', json=payload)
        print(f'Status: {r.status_code}')
        if r.status_code == 200:
            data = r.json()
            for field in ['review', 'bugs', 'refactored', 'docs', 'health_score', 
                          'risk_level', 'analysis_status', 'agent_providers', 
                          'agent_errors', 'metrics', 'refactor_explanation']:
                if field in data:
                    print(f'  {field}: {data[field]!r}')
                else:
                    print(f'  {field}: NOT IN RESPONSE')

asyncio.run(test_analyze())