"""Prueba REAL del intérprete con IA (zWeb-22): gasta centavos de la cuenta de Anthropic.

No usa la base de datos. Lee la clave de ANTHROPIC_API_KEY (.env o entorno) y no
la muestra. El archivo lleva una pregunta por línea:

  .\\venv\\Scripts\\python.exe -m scripts.probar_interprete preguntas.txt "mi esposo" "mis hijos"
"""
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from app.services import interprete_ia as ia


def main() -> None:
    load_dotenv(override=True)   # la de .env manda sobre otra que haya en la terminal
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    if not ia.clave_configurada():
        sys.exit(f"Falta {ia.VAR_CLAVE}.")
    preguntas = [p.strip() for p in Path(sys.argv[1]).read_text(encoding="utf-8-sig").splitlines() if p.strip()]
    ahora, entendidas = datetime.now(ia.LIMA), 0
    print(f"Ahora: {ahora.isoformat(timespec='seconds')}")
    for p in preguntas:
        inicio = time.monotonic()
        r = ia.interpretar(p, ahora, sys.argv[2:])
        entendidas += r["entendido"]
        print(f"\n{p}\n  {int((time.monotonic() - inicio) * 1000)} ms  {json.dumps(r, ensure_ascii=False)}")
    print(f"\nEntendidas: {entendidas} de {len(preguntas)}")


if __name__ == "__main__":
    main()
