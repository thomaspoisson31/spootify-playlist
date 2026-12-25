"""Point d'entrée pratique pour lancer Spootify AI localement."""

import os
from pathlib import Path
import uvicorn
from dotenv import load_dotenv

for _env_candidate in (Path(".env"), Path("mystuff.env")):
    if _env_candidate.is_file():
        load_dotenv(_env_candidate)
        break


def main() -> None:
    host = os.getenv("APP_HOST", "127.0.0.1")
    port = int(os.getenv("APP_PORT", "8000"))
    print(f"\n  Spootify AI demarre sur http://{host}:{port}\n")
    uvicorn.run(
        "app.main:app",
        host=host,
        port=port,
        reload=True,
    )


if __name__ == "__main__":
    main()
