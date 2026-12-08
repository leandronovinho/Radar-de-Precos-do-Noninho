"""Leitor de cupons em tempo real.

Fica conectado ao Telegram com a sua conta (como o app do celular). Quando qualquer canal que você
segue posta um cupom de loja, ele manda para o seu robô na hora (1 a 3 segundos).

Usa a mesma regra de cupons do coletor.py (que fica na pasta de cima).

Uso:
  python leitor.py --login   (só na primeira vez: pede o seu número e o código que chega no Telegram)
  python leitor.py           (fica rodando; o serviço do servidor faz isso sozinho)

Configuração no arquivo .env (ao lado deste arquivo):
  API_ID, API_HASH   -> de https://my.telegram.org
  BOT_TOKEN          -> token do @radardonovinho_bot
  CHAT_ID            -> para quem o robô manda os cupons
  LOJAS              -> opcional: "Shopee,Mercado Livre" (vazio = todas)
  CANAIS             -> opcional: só estes canais, separados por vírgula (vazio = todos os canais que você segue)
  SO_CUPOM_DE_LOJA   -> 1 (padrão) = só cupons de loja; 0 = também os que vêm junto de um produto
"""
import asyncio
import getpass
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from telethon import TelegramClient, events

PASTA = Path(__file__).resolve().parent
sys.path.insert(0, str(PASTA.parent))
import coletor as c  # noqa: E402  (regras de cupom do radar)

ARQ_ENV = PASTA / ".env"
ARQ_VISTOS = PASTA / "vistos.json"
SESSAO = str(PASTA / "sessao")
VALIDADE_VISTO = timedelta(days=c.DIAS_CUPONS + 2)


def ler_env():
    cfg = {}
    if ARQ_ENV.exists():
        for linha in ARQ_ENV.read_text(encoding="utf-8").splitlines():
            if "=" in linha and not linha.strip().startswith("#"):
                k, v = linha.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    cfg.update({k: v for k, v in os.environ.items() if k in ("API_ID", "API_HASH", "BOT_TOKEN", "CHAT_ID", "LOJAS", "CANAIS",
                                                               "SO_CUPOM_DE_LOJA")})
    return cfg


def configurar():
    """Primeira vez: pergunta as chaves e grava no .env (fica só neste computador)."""
    print("\n=== Configuração do leitor de cupons ===")
    print("Pegue o api_id e o api_hash em https://my.telegram.org (API development tools).")
    api_id = input("api_id (só números): ").strip()
    api_hash = input("api_hash: ").strip()
    print("O token do robô é o do @radardonovinho_bot (no @BotFather: /mybots > radardonovinho_bot > API Token).")
    token = input("Token do robô (cole com Ctrl+V e aperte Enter): ").strip()
    chat = input("Para quem mandar os cupons [Enter = você, 1120643798]: ").strip() or "1120643798"
    ARQ_ENV.write_text(f"API_ID={api_id}\nAPI_HASH={api_hash}\nBOT_TOKEN={token}\nCHAT_ID={chat}\n"
                       "LOJAS=\nCANAIS=\nSO_CUPOM_DE_LOJA=1\n", encoding="utf-8")
    print("Configuração salva.\n")


def completar_token():
    """Se o token do robô ficou vazio, pede só ele (aparecendo na tela) e grava."""
    linhas = ARQ_ENV.read_text(encoding="utf-8").splitlines()
    print("\nFalta o token do robô @radardonovinho_bot.")
    print("No Telegram, conversa com o BotFather: toque no código da última mensagem para copiar.")
    token = ""
    while ":" not in token:
        token = input("Cole aqui com Ctrl+V e aperte Enter: ").strip()
        if ":" not in token:
            print("Isso não parece um token (ele tem números, dois-pontos e letras). Tente de novo.")
    linhas = [l for l in linhas if not l.startswith("BOT_TOKEN=")] + [f"BOT_TOKEN={token}"]
    ARQ_ENV.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    print("Token salvo.\n")


if "--login" in sys.argv:
    if not ARQ_ENV.exists():
        configurar()
    if not ler_env().get("BOT_TOKEN"):
        completar_token()
CFG = ler_env()
LOJAS = [l.strip() for l in CFG.get("LOJAS", "").split(",") if l.strip()]
CANAIS = [x.strip().lstrip("@").removeprefix("https://t.me/").removeprefix("t.me/") for x in CFG.get("CANAIS", "").split(",") if x.strip()]
SO_LOJA = CFG.get("SO_CUPOM_DE_LOJA", "1") != "0"


def carregar_vistos():
    try:
        return json.loads(ARQ_VISTOS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def salvar_vistos(vistos):
    limite = (datetime.now(timezone.utc) - VALIDADE_VISTO).isoformat()
    vistos = {k: v for k, v in vistos.items() if v >= limite}
    ARQ_VISTOS.write_text(json.dumps(vistos), encoding="utf-8")
    return vistos


DESTINO = {"chat": None, "eu": None}


def enviar(texto):
    """Manda pelo robô. Tenta 3 vezes se a internet falhar."""
    for tentativa in range(3):
        try:
            chat = DESTINO["chat"] or int(CFG["CHAT_ID"])
            r = requests.post(f"https://api.telegram.org/bot{CFG['BOT_TOKEN']}/sendMessage", timeout=15,
                              json={"chat_id": chat, "text": texto, "parse_mode": "HTML",
                                    "disable_web_page_preview": True})
            if r.status_code in (400, 403) and DESTINO["eu"] and chat != DESTINO["eu"]:
                print("o robô não consegue falar com o CHAT_ID; mandando para a conta logada", flush=True)
                DESTINO["chat"] = DESTINO["eu"]
                continue
            if r.status_code == 429:  # muitas mensagens seguidas: o Telegram pede para esperar
                time.sleep(r.json().get("parameters", {}).get("retry_after", 3))
                continue
            r.raise_for_status()
            return True
        except requests.RequestException as erro:
            print(f"falha ao enviar ({erro}), tentativa {tentativa + 1}", flush=True)
            time.sleep(2)
    return False


def sinal_de_vida():
    """Avisa o radar do GitHub que o PC está ligado (grava a hora numa descrição escondida do robô)."""
    try:
        requests.post(f"https://api.telegram.org/bot{CFG['BOT_TOKEN']}/setMyShortDescription", timeout=15,
                      json={"short_description": f"pc {int(time.time())}", "language_code": "ia"})
    except requests.RequestException:
        pass


async def batimento(cliente):
    """A cada minuto, enquanto estiver conectado, diz ao GitHub que o PC está ligado.
    Quando o PC desliga, o sinal para e o GitHub volta a mandar os cupons sozinho."""
    while True:
        if cliente.is_connected():
            await asyncio.to_thread(sinal_de_vida)
        await asyncio.sleep(60)


def cupons_do_post(texto, canal, link_post):
    """Devolve a lista de cupons do post que devem ser avisados: [(chave, mensagem)]."""
    texto = c.RE_INVISIVEL.sub("", texto or "")
    if not c.RE_CTX_CUPOM.search(texto):
        return [], []
    achados = c.extrair_cupons(texto)
    if not achados:
        return [], []
    p = {"texto": texto, "loja": ""}
    loja = c.loja_do_cupom(p)
    if c.RE_ESGOTADO.search(texto) and len(texto) < 200:
        return [], [(f"{loja}|{a['codigo']}", a["codigo"], loja) for a in achados]  # aviso de "esgotou"
    geral = not c.interpretar_post(texto) or bool(re.match(r"(?is)^\W*(novo\s+)?cupo", texto.strip()))
    if SO_LOJA and not geral:
        return [], []
    if LOJAS and loja not in LOJAS:
        return [], []
    link = c.link_resgate(texto)
    saida = []
    for a in achados:
        partes = [f"🎟 <b>Cupom {html.escape(loja or 'novo')}</b>" + (f" · {html.escape(a['desc'])}" if a["desc"] else ""),
                  f"<code>{html.escape(a['codigo'])}</code>  (toque para copiar)"]
        links = []
        if link:
            links.append(f'<a href="{html.escape(link)}">🔗 Resgatar</a>')
        if link_post:
            links.append(f'<a href="{html.escape(link_post)}">📣 {html.escape(canal)}</a>')
        if links:
            partes.append(" · ".join(links))
        saida.append((f"{loja}|{a['codigo']}", "\n".join(partes)))
    return saida, []


async def principal(somente_login=False):
    faltando = [k for k in ("API_ID", "API_HASH", "BOT_TOKEN", "CHAT_ID") if not CFG.get(k)]
    if faltando:
        sys.exit(f"Faltam no arquivo .env: {', '.join(faltando)}")
    cliente = TelegramClient(SESSAO, int(CFG["API_ID"]), CFG["API_HASH"])
    if somente_login:
        await cliente.start()  # pergunta o número, o código e a senha de duas etapas (se tiver)
    else:
        await cliente.connect()
        if not await cliente.is_user_authorized():
            await cliente.disconnect()
            sys.exit("Ainda não fez o login: rode o INSTALAR.")
    eu = await cliente.get_me()
    print(f"conectado como {eu.first_name}", flush=True)
    DESTINO["eu"] = eu.id
    if somente_login:
        print("Login feito! Agora o serviço pode rodar sozinho.")
        await cliente.disconnect()
        return

    vistos = carregar_vistos()
    enviados = {}  # chave -> hora, para avisar "esgotou" só de cupom que eu mandei

    filtro = CANAIS or None

    @cliente.on(events.NewMessage(chats=filtro))
    async def ao_receber(evento):
        nonlocal vistos
        if not evento.is_channel or (evento.is_group and not filtro):
            return  # só canais (grupos de conversa ficam de fora, a não ser que estejam na lista CANAIS)
        chat = await evento.get_chat()
        nome = getattr(chat, "username", None) or getattr(chat, "title", "canal")
        link_post = f"https://t.me/{chat.username}/{evento.id}" if getattr(chat, "username", None) else ""
        novos, esgotados = cupons_do_post(evento.raw_text, nome, link_post)
        agora = datetime.now(timezone.utc).isoformat()
        for chave, msg in novos:
            if chave in vistos:
                continue
            vistos[chave] = agora
            if enviar(msg):
                enviados[chave] = agora
                print(f"{datetime.now():%H:%M:%S} cupom {chave} de {nome}", flush=True)
        for chave, codigo, loja in esgotados:
            if chave in enviados and not vistos.get("esg|" + chave):
                vistos["esg|" + chave] = agora
                enviar(f"⚠️ Cupom <code>{html.escape(codigo)}</code> ({html.escape(loja or 'loja')}) esgotou, segundo {html.escape(nome)}.")
        if novos or esgotados:
            vistos = salvar_vistos(vistos)

    asyncio.get_running_loop().create_task(batimento(cliente))
    enviar("✅ Leitor de cupons ligado. A partir de agora os cupons de loja chegam aqui na hora.")
    print("ouvindo os canais...", flush=True)
    await cliente.run_until_disconnected()


def so_uma_copia():
    """Impede dois leitores ao mesmo tempo (mandariam cada cupom duas vezes)."""
    import socket
    trava = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        trava.bind(("127.0.0.1", 47291))
    except OSError:
        sys.exit("Já tem um leitor rodando.")
    return trava


if __name__ == "__main__":
    _trava = None if "--login" in sys.argv else so_uma_copia()
    asyncio.run(principal(somente_login="--login" in sys.argv))
