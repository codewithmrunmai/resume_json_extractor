# Resume → Valid JSON (demo)

PDF → text → prompt → LLM (schema) → Pydantic validate → retry once → store / human review

```bash
pip install -r requirements.txt
ollama pull llama3.2          # free, local (~2 GB); or: export MODEL=llama2
python resume_parser.py samples/clean.pdf
python resume_parser.py samples/hidden_text.pdf   # hidden white-text injection test
```

Results land in `output/accepted/` or `output/review_queue/`, tagged with `prompt_version` and `model`.
