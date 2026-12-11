from fastapi import FastAPI

app = FastAPI(title="LogSleuth")

@app.get("/health")
def health():
    return {"status": "ok"}