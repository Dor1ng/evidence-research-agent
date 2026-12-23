"""Run the sibling's real ASGI routes in a separate process (both packages are app)."""

import json
from pathlib import Path
import subprocess
import sys

from app.models import EvidenceAnswerResponse, EvidenceRetrieveResponse


def test_evidencelab_wire_contract(tmp_path):
    producer = Path(__file__).resolve().parents[2] / "evidence-lab"
    script = """
import json
import sys
from pathlib import Path
from fastapi.testclient import TestClient
from app.main import create_app
from tests.support import FixedEmbedder, collection_settings as make_settings
from app.llm import LLMCompletion

class FixedLLM:
    model_name="fake"
    def complete(self, **kwargs):
        text="每条回答都引用真实 Chunk。"
        result=dict(answer=text+"[C1]",claims=[dict(text=text,citation_ids=["C1"])])
        return LLMCompletion(content=json.dumps(result),prompt_tokens=30,completion_tokens=10,total_tokens=40)

root=Path(sys.argv[1])
app=create_app(make_settings(root),embedder=FixedEmbedder(),llm_client=FixedLLM())
with TestClient(app) as c:
    upload=c.post('/api/v1/ingest',files={'file':('source.md', 'EvidenceLab 的每条回答都引用真实 Chunk。'.encode(), 'text/markdown')})
    upload.raise_for_status()
    result={}
    for endpoint in ['retrieve','answer']:
        response=c.post('/api/v1/'+endpoint,json={'query':'回答引用什么？'})
        response.raise_for_status()
        result[endpoint]=response.json()
    (root/'payload.json').write_text(json.dumps(result),encoding='utf8')
"""
    subprocess.run(
        [sys.executable, "-B", "-c", script, str(tmp_path)],
        cwd=producer,
        check=True,
        timeout=90,
    )
    data = json.loads((tmp_path / "payload.json").read_bytes())
    answer = EvidenceAnswerResponse.model_validate(data["answer"])
    hits = EvidenceRetrieveResponse.model_validate(data["retrieve"]).hits
    assert answer.citations[0].chunk_id == hits[0].chunk.chunk_id
    assert answer.timings_ms and answer.token_usage.total_tokens == 40
