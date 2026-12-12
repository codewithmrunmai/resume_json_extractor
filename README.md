# Resume → Valid JSON (demo)

PDF → text → prompt → LLM (schema) → Pydantic validate → retry once → store / human review

```bash
pip install -r requirements.txt
ollama pull llama3.2          # free, local (~2 GB); or: export MODEL=llama2
python resume_parser.py samples/clean.pdf
python resume_parser.py samples/hidden_text.pdf   # hidden white-text injection test
```

Results land in `output/accepted/` or `output/review_queue/`, tagged with `prompt_version` and `model`.

## Resume Service (REST API)

`POST /resumes`: Validate (422) → AuthN (401) → Idempotency (replay) → Rate limit (429) → Extract (resume_parser LLM step) → one transaction (201)
`GET /resumes/{id}`: adds AuthZ, so only the owner can read it (403)

```bash
pip install -r requirements.txt
uvicorn service.app:app --reload     # then open http://127.0.0.1:8000/docs
python3 -m service.test_run          # every scenario, fake LLM (fast)
REAL_LLM=1 MODEL=llama2 python3 -m service.test_run   # same, real Ollama calls
```
