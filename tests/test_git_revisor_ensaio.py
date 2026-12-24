"""`git push --dry-run` nunca vira envio: nem reenvio agendado, nem correção, nem QA.

Os testes de ponta a ponta usam o git e o wrapper de verdade, com um
repositório local como remoto.
"""

from __future__ import annotations

import contextlib
import fcntl
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

_RAIZ = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("git_revisor", _RAIZ / "git_revisor.py")
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

SHA = "a" * 40


def _git(repo: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True,
                          text=True, timeout=90, env={**os.environ, **env})


def _script(caminho: Path, corpo: str) -> str:
    caminho.write_text("#!/bin/sh\n" + corpo, encoding="utf-8")
    caminho.chmod(0o755)
    return str(caminho)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """Repo com remoto bare, hook pre-push real e um commit ainda não enviado."""
    vazio = tmp_path / "gitconfig"
    vazio.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(vazio))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(vazio))
    for var in ("REVISOR_INTERNO", "REVISOR_PULAR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("REVISOR_CMD_GITLEAKS", _script(tmp_path / "leaks", "exit 0\n"))
    monkeypatch.setenv("REVISOR_CMD_REVISAR", _script(
        tmp_path / "revisar",
        'echo "- [MEDIA] a.py:1 — problema simulado — corrija"\n'
        'echo "VEREDITO: REPROVADO"\n'))
    trabalhador = _script(tmp_path / "worker", f'echo x >> "{tmp_path}/worker.log"\nexit 1\n')
    for sufixo in ("", "_MUSE", "2", "3"):
        monkeypatch.setenv(f"REVISOR_CMD_WORKER{sufixo}", trabalhador)
    remoto, caminho = tmp_path / "remoto.git", tmp_path / "repo"
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "pre-push").symlink_to(_RAIZ / "hooks" / "_wrapper.sh")
    subprocess.run(["git", "init", "-q", "--bare", str(remoto)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(caminho)], check=True)
    for chave, valor in (("user.name", "teste"), ("user.email", "t@example.invalid"),
                         ("revisor.check", "true"), ("revisor.ordem", "check-primeiro"),
                         ("revisor.esperaChecksPush", "0"),
                         ("alias.ensaia", "push --dry-run"),
                         ("alias.ensaiash", "!git push -n")):
        _git(caminho, "config", chave, valor)
    _git(caminho, "remote", "add", "origin", str(remoto))
    for i in (1, 2):
        (caminho / "a.py").write_text(f"x = {i}\n", encoding="utf-8")
        _git(caminho, "add", "a.py")
        assert _git(caminho, "commit", "-qm", f"c{i}").returncode == 0
        if i == 1:
            assert _git(caminho, "push", "-qu", "origin", "main").returncode == 0
    _git(caminho, "config", "core.hooksPath", str(hooks))
    monkeypatch.chdir(caminho)
    yield caminho
    # nenhum filho desacoplado sobrevive ao teste
    for arq in (caminho / ".git/revisor").glob("*/*.json"):
        pid = (json.loads(arq.read_text(encoding="utf-8")) or {}).get("pid")
        if isinstance(pid, int):
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.fixture
def lock_ocupado(repo):
    """Lock global de checks preso por outro processo (aqui, o próprio teste)."""
    caminho = mod.arquivo_trava_checks()
    caminho.parent.mkdir(parents=True, exist_ok=True)
    with caminho.open("a") as arq:
        fcntl.flock(arq, fcntl.LOCK_EX)
        yield


def _log(repo: Path) -> str:
    arq = repo / ".git/revisor/log.txt"
    return arq.read_text(encoding="utf-8") if arq.exists() else ""


def _pedidos(repo: Path, pasta: str) -> list[Path]:
    return list((repo / ".git/revisor" / pasta).glob("*.json"))


ENSAIOS = [("push", "--dry-run", "origin", "main"),
           ("push", "origin", "main", "-n"),
           ("ensaia", "origin", "main"),
           ("ensaiash", "origin", "main")]


@pytest.mark.parametrize("args", ENSAIOS, ids=" ".join)
def test_ensaio_com_lock_ocupado_nao_agenda_reenvio(repo, lock_ocupado, args):
    p = _git(repo, *args)

    saida = p.stdout + p.stderr
    assert p.returncode != 0
    assert mod.MARCADOR_PUSH_SEGURADO in saida
    assert mod.MARCADOR_RETENTATIVA_AGENDADA not in saida
    assert "ensaio" in saida
    assert not _pedidos(repo, "retentar-push")
    assert "retentar-push disparado" not in _log(repo)


def test_variavel_explicita_marca_ensaio(repo, lock_ocupado):
    p = _git(repo, "push", "origin", "main", REVISOR_ENSAIO="1")
    assert mod.MARCADOR_PUSH_SEGURADO in p.stdout + p.stderr
    assert not _pedidos(repo, "retentar-push")


def test_push_normal_com_lock_ocupado_continua_agendando(repo, lock_ocupado):
    p = _git(repo, "push", "origin", "main")

    assert p.returncode != 0
    assert mod.MARCADOR_RETENTATIVA_AGENDADA in p.stdout + p.stderr
    assert len(_pedidos(repo, "retentar-push")) == 1


@pytest.mark.parametrize("modo", ["fundo", "frente"])
def test_ensaio_reprovado_nao_corrige_nem_envia(repo, tmp_path, modo):
    _git(repo, "config", "revisor.correcaoPush", modo)
    antes = _git(repo, "rev-parse", "HEAD").stdout

    p = _git(repo, "push", "--dry-run", "origin", "main")

    assert p.returncode != 0
    assert "ensaio" in p.stdout + p.stderr
    assert "problema simulado" in p.stdout + p.stderr
    assert "push em fundo disparado" not in _log(repo)
    assert not (tmp_path / "worker.log").exists()
    assert _git(repo, "rev-parse", "HEAD").stdout == antes


def test_push_normal_reprovado_continua_corrigindo_em_fundo(repo, tmp_path):
    _git(repo, "push", "origin", "main")

    assert "push em fundo disparado" in _log(repo)
    limite = time.monotonic() + 30
    while _pedidos(repo, "push-fundo") and time.monotonic() < limite:
        time.sleep(0.1)
    assert (tmp_path / "worker.log").exists()


def test_ensaio_nao_dispara_qa(repo, monkeypatch):
    """Sem a guarda, o mesmo pedido dispara `qa`, que pode corrigir e enviar."""
    monkeypatch.setenv("REVISOR_QA", "1")
    monkeypatch.setattr(mod, "classificar_risco", lambda *a: ("medio", []))
    real, disparos = subprocess.Popen, []

    def falso(argv, *args, **kwargs):
        if "qa" in argv:
            disparos.append(argv)
            raise OSError("sem disparo no teste")
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(mod.subprocess, "Popen", falso)
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    for ensaio, esperados in ((True, 0), (False, 1)):
        monkeypatch.setattr(mod, "_PUSH_ENSAIO", ensaio)
        mod.disparar_qa([sha], sha, str(repo), f"{sha}~1", "origin",
                        "refs/heads/main")
        assert len(disparos) == esperados


@pytest.mark.parametrize("ensaio", [True, False])
def test_trava_de_revisao_esgotada(repo, monkeypatch, capsys, ensaio):
    agendados = []
    monkeypatch.setattr(mod, "_PUSH_ENSAIO", ensaio)
    monkeypatch.setattr(mod, "trava_por_branch", lambda: True)
    monkeypatch.setattr(mod, "trava_revisao",
                        lambda *a, **k: contextlib.nullcontext(False))
    monkeypatch.setattr(mod, "disparar_retentar_push",
                        lambda *a, **k: agendados.append(a) or True)
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    assert mod.esperar_fila_e_revisar(
        [(sha, f"{sha}~1", "refs/heads/main", "refs/heads/main")], "origin") == 1

    assert len(agendados) == (0 if ensaio else 1)
    assert ("ensaio" in capsys.readouterr().out) is ensaio


def test_reenvio_recusado_na_propria_funcao(repo, monkeypatch):
    """Vale para os dois pontos que agendam: lock de checks e trava de revisão."""
    monkeypatch.setattr(mod, "_PUSH_ENSAIO", True)
    assert mod.disparar_retentar_push(SHA, "origin", "refs/heads/main",
                                      "refs/heads/main", str(repo)) is False
    assert not _pedidos(repo, "retentar-push")


@pytest.mark.parametrize("linha, esperado", [
    ("git push", False),
    ("git push --dry-run", True),
    ("/usr/bin/git -C /tmp/x -c a.b=c push origin main -n", True),
    ("git --git-dir /x --no-pager push --dry", True),
    ("git-push -n", True),
    ("git push -vn", True),
    ("git push -nq --no-dry-run", False),
    ("git push --no-dry-run --dry-run", True),
    ("git push -o -n", False),
    ("git push -on", False),
    ("git push -vo --dry-run", False),
    ("git push --push-option --dry-run", False),
    ("git push --repo=x --dry-run", True),
    ("git push --delete origin velha", False),
    ("git push origin -- --dry-run", False),
    ("git -C push fetch --dry-run", None),
    ("git commit -m push", None),
    ("bash git push --dry-run", None),
    ("git", None),
    ("", None),
])
def test_leitura_da_linha_de_comando(linha, esperado):
    assert mod._ensaio_no_argv(linha.split()) is esperado


def _arvore(monkeypatch, *linhas: str) -> None:
    """Ancestrais simulados, do pai para cima."""
    monkeypatch.setattr(mod.os, "getppid", lambda: 100)
    monkeypatch.setattr(mod, "_pai_e_argv", lambda pid: (
        pid + 1, linhas[pid - 100].split()) if pid - 100 < len(linhas) else None)


@pytest.mark.parametrize("linhas, esperado", [
    (("bash pre-push", "git push -n"), True),
    (("bash pre-push", "git push", "git push --dry-run"), False),
    # suíte rodando como check de um ensaio: o push de fora não é o deste hook
    (("pytest", "python3 /x/git_revisor.py hook pre-push o u",
      "git push --dry-run"), False),
    (("bash", "zsh"), False),
])
def test_vale_o_git_push_mais_proximo(monkeypatch, linhas, esperado):
    _arvore(monkeypatch, *linhas)
    assert mod.push_de_ensaio() is esperado


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="depende de /proc")
def test_argumento_vazio_nao_some_da_leitura():
    """`-o "" -n` sem o vazio viraria `-o -n`, que não é ensaio."""
    comando = ["sh", "-c", "read x", "", "-n"]
    filho = subprocess.Popen(comando, stdin=subprocess.PIPE)
    try:
        assert mod._pai_e_argv(filho.pid) == (os.getpid(), comando)
    finally:
        filho.kill()
        filho.communicate()


def test_argv_nativo_sem_proc_preserva_espacos_e_vazio():
    pytest.importorskip("psutil")
    comando = ["sh", "-c", "read x", "/tmp/meu projeto", "", "-n"]
    with subprocess.Popen(comando, stdin=subprocess.PIPE) as filho:
        try:
            assert mod._pai_e_argv_ps(filho.pid) == (os.getpid(), comando)
        finally:
            filho.kill()


def test_leitura_por_ps_sem_proc(monkeypatch):
    monkeypatch.setitem(sys.modules, "psutil", None)
    pai, argv = mod._pai_e_argv_ps(os.getpid())
    assert pai == os.getppid()
    assert argv


@pytest.mark.parametrize("pid, linha", [
    (1, "git push -n"),
    (42, "git -C /tmp/meu projeto push --dry-run"),
    (42, "git -C  push -o  -n"),
])
def test_ancestral_em_ensaio_com_lock_ocupado(repo, lock_ocupado, monkeypatch,
                                              capsys, pid, linha):
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    with monkeypatch.context() as m:
        m.setattr(mod.os, "getppid", lambda: pid)
        m.setattr(mod, "_pai_e_argv", mod._pai_e_argv_ps)
        m.setitem(sys.modules, "psutil", None)
        m.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(
            a, 0, stdout=f"  0 {linha}\n"))
        ensaio = mod.push_de_ensaio()

    assert ensaio
    monkeypatch.setattr(mod, "_PUSH_ENSAIO", ensaio)
    monkeypatch.setattr(mod, "_PUSH_PRIMEIRO_PLANO", True)
    assert mod.esperar_fila_e_revisar(
        [(sha, f"{sha}~1", "refs/heads/main", "refs/heads/main")], "origin") == 1
    saida = capsys.readouterr().out
    assert mod.MARCADOR_PUSH_SEGURADO in saida
    assert "ensaio" in saida
    assert not _pedidos(repo, "retentar-push")
