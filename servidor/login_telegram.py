"""Login do Telegram no servidor (só uma vez). Depois disso o radar recebe os posts dos canais na hora.

Uso, no servidor:  python3 ~/radar/servidor/login_telegram.py
Pede o api_id e o api_hash (de https://my.telegram.org, os mesmos do leitor de cupons do PC),
o número do celular e o código que o Telegram manda. Tudo fica só no servidor, em ~/.radar.
"""
import asyncio
import getpass
from pathlib import Path

from telethon import TelegramClient

PASTA = Path.home() / ".radar"
PASTA.mkdir(mode=0o700, exist_ok=True)
ARQ_ENV = PASTA / "telegram.env"


async def principal():
    if ARQ_ENV.exists():
        cfg = dict(l.split("=", 1) for l in ARQ_ENV.read_text(encoding="utf-8").splitlines() if "=" in l)
        api_id, api_hash = cfg["API_ID"].strip(), cfg["API_HASH"].strip()
    else:
        print("\nPegue em https://my.telegram.org (API development tools) ou no arquivo .env do leitor do PC.")
        api_id = input("api_id (só números): ").strip()
        api_hash = ""
        while len(api_hash) != 32:
            api_hash = input("api_hash (cole e aperte Enter): ").strip()
            if len(api_hash) != 32:
                print(f"O api_hash tem 32 letras e números; entrou {len(api_hash)}. Cole de novo.")
        ARQ_ENV.write_text(f"API_ID={api_id}\nAPI_HASH={api_hash}\n", encoding="utf-8")
        ARQ_ENV.chmod(0o600)
    cliente = TelegramClient(str(PASTA / "telegram"), int(api_id), api_hash,
                             device_model="Radar servidor", system_version="Oracle", app_version="1.0")
    await cliente.start()  # pergunta o número, o código e a senha de duas etapas
    eu = await cliente.get_me()
    print(f"\nLogin feito como {eu.first_name}! O radar já vai ouvir os canais na hora.")
    await cliente.disconnect()
    (PASTA / "telegram.session").chmod(0o600)


asyncio.run(principal())
