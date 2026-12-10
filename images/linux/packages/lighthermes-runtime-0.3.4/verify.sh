lighthermes-python -c "import openai, anthropic, yaml, pytest, colorama, sqlite3; conn = sqlite3.connect(':memory:'); conn.execute('CREATE VIRTUAL TABLE t USING fts5(x)'); conn.close()"
python3 -c "import openai, anthropic, yaml, pytest, colorama"
pytest --version | grep -q "9.2.0"
