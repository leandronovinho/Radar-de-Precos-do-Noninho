"""Radar em tempo real: roda no servidor da Oracle e repassa no canal, em segundos, as ofertas novas
dos canais de promoção com os seus links de afiliado.

O GitHub continua cuidando do site, do histórico e do robô Meus Cupons. Este programa só posta no canal.
Ele lê o histórico de preços que o GitHub monta (dados/indice.json) para dar o veredito de cada oferta."""
import asyncio
import importlib
import json
import threading
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

CASA = Path.home()
ARQ_ESTADO = CASA / "radar-estado.json"
ARQ_ENV = CASA / "radar.env"
SITE = "https://radardonovinho.github.io/"
INTERVALO = 25                      # segundos entre uma leitura dos canais e a próxima
ATUALIZAR_A_CADA = 10 * 60          # puxa do GitHub o código, os canais e o histórico
GUARDAR_POSTS = timedelta(hours=2)  # posts recentes que ficam na memória
ARQ_TG_ENV = CASA / ".radar" / "telegram.env"      # API_ID e API_HASH (criados pelo login_telegram.py)
SESSAO_TG = CASA / ".radar" / "telegram"           # sessão da conta do Telegram (login_telegram.py)
FILA = []                    # posts que o Telegram entregou na hora
FILA_TRAVA = threading.Lock()
CHEGOU = threading.Event()


def log(msg):
    print(f"{datetime.now().strftime('%d/%m %H:%M:%S')} {msg}", flush=True)


def git(*args, timeout=180):
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, timeout=timeout)


def puxar_github():
    """Atualiza a pasta com o que está no GitHub. Devolve True se o código mudou."""
    antes = git("rev-parse", "HEAD:coletor.py").stdout.strip() + git("rev-parse", "HEAD:servidor/tempo_real.py").stdout.strip()
    git("fetch", "-q", "--depth", "1", "origin", "main")
    git("reset", "-q", "--hard", "origin/main")
    depois = git("rev-parse", "HEAD:coletor.py").stdout.strip() + git("rev-parse", "HEAD:servidor/tempo_real.py").stdout.strip()
    return antes != depois


def carregar_segredos():
    """Os segredos chegam do GitHub cifrados com a chave pública deste servidor (servidor/segredos.enc)."""
    enc, chave = REPO / "servidor" / "segredos.enc", REPO / "servidor" / "segredos.key.enc"
    privada = CASA / ".radar" / "chave.pem"
    if enc.exists() and chave.exists() and privada.exists():
        k = subprocess.run(["openssl", "pkeyutl", "-decrypt", "-inkey", str(privada), "-in", str(chave)],
                           capture_output=True, timeout=30)
        if k.returncode == 0:
            txt = subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-pass", "stdin", "-in", str(enc)],
                                 input=k.stdout, capture_output=True, timeout=30)
            if txt.returncode == 0:
                ARQ_ENV.write_bytes(txt.stdout)
                ARQ_ENV.chmod(0o600)
    if ARQ_ENV.exists():
        for linha in ARQ_ENV.read_text(encoding="utf-8").splitlines():
            if "=" in linha:
                k, v = linha.split("=", 1)
                os.environ[k.strip()] = v.strip()
    return os.environ.get("TELEGRAM_TOKEN", "").strip()


def ler_historico():
    arq = REPO / "dados" / "indice.json"
    try:
        dados = json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {p["id"]: p for p in dados.get("produtos", [])}


def ouvir_telegram(canais_lidos):
    """Com a conta do Telegram logada, recebe os posts dos canais no mesmo segundo (sem esperar a página t.me)."""
    if not ARQ_TG_ENV.exists() or not SESSAO_TG.with_suffix(".session").exists():
        log("telegram: sem login (rode servidor/login_telegram.py); seguindo só pela página t.me")
        return
    try:
        from telethon import TelegramClient, events
    except ImportError:
        log("telegram: telethon não instalado; seguindo só pela página t.me")
        return
    cfg = dict(l.split("=", 1) for l in ARQ_TG_ENV.read_text(encoding="utf-8").splitlines() if "=" in l)

    def rodar():
        asyncio.set_event_loop(asyncio.new_event_loop())
        cliente = TelegramClient(str(SESSAO_TG), int(cfg["API_ID"].strip()), cfg["API_HASH"].strip())

        @cliente.on(events.NewMessage())
        async def ao_receber(evento):
            chat = await evento.get_chat()
            nome = getattr(chat, "username", None)
            if not evento.is_channel or not nome or nome.lower() not in canais_lidos():
                return
            post = {"post": f"{nome}/{evento.id}", "data": evento.date.astimezone(timezone.utc).isoformat(),
                    "texto": evento.raw_text or "", "foto": ""}
            with FILA_TRAVA:
                FILA.append(post)
            CHEGOU.set()

        async def principal():
            await cliente.connect()
            if not await cliente.is_user_authorized():
                log("telegram: a sessão não está logada; rode servidor/login_telegram.py")
                return
            log("telegram: ouvindo os canais na hora")
            await cliente.run_until_disconnected()

        while True:
            try:
                asyncio.get_event_loop().run_until_complete(principal())
            except Exception as erro:
                log(f"telegram: caiu ({type(erro).__name__}: {erro}); reconectando")
            time.sleep(10)

    threading.Thread(target=rodar, daemon=True).start()


def estado_inicial(c):
    """Na primeira vez, começa de onde o GitHub parou, para não repetir no canal o que ele já postou."""
    if ARQ_ESTADO.exists():
        return json.loads(ARQ_ESTADO.read_text(encoding="utf-8"))
    try:
        do_github = json.loads(c.ARQ_ESTADO.read_text(encoding="utf-8")).get("_canal", {})
    except (OSError, ValueError):
        do_github = {}
    return {"_canal": do_github}


def main():
    puxar_github()
    import coletor as c
    token = carregar_segredos()
    if not token:
        log("ainda sem os segredos (TELEGRAM_TOKEN). Tento de novo em 1 minuto.")
        time.sleep(60)
        sys.exit(1)
    importlib.reload(c)  # recarrega com os segredos no ambiente
    estado = estado_inicial(c)
    historico = ler_historico()
    todos = {}
    ultima_atualizacao = time.time()
    lista = {"canais": set()}
    ouvir_telegram(lambda: lista["canais"])
    proxima_pagina = 0
    log(f"radar em tempo real ligado, {len(historico)} produtos no histórico")

    while True:
        inicio = time.time()
        try:
            if time.time() - ultima_atualizacao > ATUALIZAR_A_CADA:
                ultima_atualizacao = time.time()
                if puxar_github():
                    log("código novo no GitHub: reiniciando")
                    ARQ_ESTADO.write_text(json.dumps(estado), encoding="utf-8")
                    sys.exit(0)  # o systemd liga de novo já com o código novo
                historico = ler_historico()
                carregar_segredos()

            canais = [l.strip() for l in c.ARQ_CANAIS.read_text(encoding="utf-8").splitlines()
                      if l.strip() and not l.strip().startswith("#")]
            lista["canais"] = {x.lower() for x in canais}
            with FILA_TRAVA:
                novos = FILA[:]
                FILA.clear()
            for post in novos:  # o que chegou na hora pelo Telegram: a foto vem da página do post
                try:
                    post["foto"] = c.foto_do_post(post["post"])
                except Exception:
                    pass
            if time.time() >= proxima_pagina:  # a página t.me continua de reserva, caso o Telegram perca algo
                proxima_pagina = time.time() + INTERVALO
                for canal in canais:
                    try:
                        novos += c.ler_canal(canal)
                    except Exception as erro:
                        log(f"{canal}: falhou ({type(erro).__name__})")
            antes = len(todos)
            c.guardar_novos(todos, novos)
            limite = (datetime.now(timezone.utc) - GUARDAR_POSTS).isoformat()
            todos = {k: v for k, v in todos.items() if v["data"] >= limite}
            if len(todos) != antes:
                for conversor in (c.converter_shopee, c.converter_aliexpress):
                    try:
                        conversor(todos)
                    except Exception as erro:
                        log(f"{conversor.__name__}: {type(erro).__name__}: {erro}")
            agora = datetime.now(timezone.utc)
            mini = c.montar_indice(todos, canais)
            for p in mini["produtos"]:
                h = historico.get(p["id"])
                if h:  # junta o histórico do site com o preço de agora, para o veredito
                    dias = {d[0]: d for d in h["dias"]}
                    dias.update({d[0]: d for d in p["dias"]})
                    p["dias"] = [dias[k] for k in sorted(dias)]
                    p["foto"] = p.get("foto") or h.get("foto", "")
            cupons = c.montar_cupons(todos)
            c.postar_no_canal(mini, cupons, estado, token, agora, SITE)
            ARQ_ESTADO.write_text(json.dumps(estado), encoding="utf-8")
        except SystemExit:
            raise
        except Exception:
            log("erro na rodada:\n" + traceback.format_exc(limit=3))
        CHEGOU.wait(timeout=max(1, proxima_pagina - time.time()))
        CHEGOU.clear()


if __name__ == "__main__":
    main()
