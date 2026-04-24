# Drivee Analytics

## Запуск

```bash
pip install -r requirements.txt
cp .env .env.local  # заполнить переменные
uvicorn main:app --host 0.0.0.0 --port 3000 --reload
```

Открыть http://localhost:3000
