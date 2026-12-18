"""Retomada de retentativas de push órfãs (retomar_retentativas_orfas / cmd_retomar)."""

from __future__ import annotations

import fcntl
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

_ARQUIVO = Path(__file__).parent.parent / "git_revisor.py"
_spec = importlib.util.spec_from_file_location("git_revisor", _ARQUIVO)
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

SHA = "a" * 40
PID_NOVO = 424242
QUANDO = "2026-12-18T10:00:00-03:00"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """Repositório git real com um commit, usado como cwd (base_dir() depende dele)."""
    caminho = tmp_path / "repo"
    caminho.mkdir()
    subprocess.run(["git", "init", "-q", str(caminho)], check=True)
    subprocess.run(["git", "-C", str(caminho), "-c", "user.name=teste",
                    "-c", "user.email=teste@example.invalid",
                    "commit", "-q", "--allow-empty", "-m", "init"], check=True)
    monkeypatch.chdir(caminho)
    return caminho


@pytest.fixture
def popen_falso(monkeypatch):
    """Intercepta só os Popen de retentar-push; o resto segue real (git)."""
    real = subprocess.Popen
    chamadas: list[list[str]] = []

    def falso(argv, *args, **kwargs):
        if isinstance(argv, list) and "retentar-push" in argv:
            chamadas.append(list(argv))
            return SimpleNamespace(pid=PID_NOVO)
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(mod.subprocess, "Popen", falso)
    return chamadas


@pytest.fixture
def avisos(monkeypatch):
    coletados: list[tuple[str, str]] = []
    monkeypatch.setattr(mod, "notificar",
                        lambda titulo, msg: coletados.append((titulo, msg)))
    return coletados


def _cmdline(argv):
    """Substituto de _ler_cmdline: argv=None simula processo inexistente."""
    def fake(pid):
        if argv is None:
            raise FileNotFoundError(pid)
        return list(argv)
    return fake


def _pasta() -> Path:
    return mod.base_dir() / "retentar-push"


def _escrever(dados: dict, sha: str = SHA) -> Path:
    pasta = _pasta()
    pasta.mkdir(parents=True, exist_ok=True)
    arq = pasta / f"{sha}.json"
    arq.write_text(json.dumps(dados) + "\n", encoding="utf-8")
    return arq


def _base(**extra) -> dict:
    dados = {"remote": "origin", "remote_ref": "refs/heads/main",
             "local_ref": "refs/heads/main", "quando": QUANDO}
    dados.update(extra)
    return dados


# ---------------------------------------------------------------- critério 1

def test_pedido_com_pid_morto_e_redisparado(repo, monkeypatch, popen_falso):
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    arq = _escrever(_base(pid=111))

    assert mod.retomar_retentativas_orfas(str(repo)) == 1

    assert popen_falso and popen_falso[0][-2:] == ["retentar-push", SHA]
    dados = json.loads(arq.read_text(encoding="utf-8"))
    assert dados["pid"] == PID_NOVO
    assert dados["retomadas"] == 1
    assert dados["quando"] == QUANDO
    log = (mod.base_dir() / "log.txt").read_text(encoding="utf-8")
    assert "retomado após processo morto (1/3)" in log


# ---------------------------------------------------------------- critério 2

def test_pid_vivo_de_retentar_push_do_mesmo_sha_nao_e_tocado(repo, monkeypatch, popen_falso):
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(
        [sys.executable, "/x/git_revisor.py", "retentar-push", SHA]))
    arq = _escrever(_base(pid=222))
    antes = arq.read_text(encoding="utf-8")

    assert mod.retomar_retentativas_orfas(str(repo)) == 0

    assert popen_falso == []
    assert arq.read_text(encoding="utf-8") == antes


def test_pid_reciclado_por_outro_programa_e_redisparado(repo, monkeypatch, popen_falso):
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(["/usr/bin/sleep", "60"]))
    arq = _escrever(_base(pid=333))

    assert mod.retomar_retentativas_orfas(str(repo)) == 1

    assert len(popen_falso) == 1
    assert json.loads(arq.read_text(encoding="utf-8"))["pid"] == PID_NOVO


def test_pid_vivo_helper_com_processo_real_e_inexistente(repo):
    # o próprio processo de teste não é retentar-push
    assert mod._pid_retentar_vivo(os.getpid(), SHA) is False
    # pid acima do limite do kernel: não existe
    assert mod._pid_retentar_vivo(999999999, SHA) is False
    assert mod._pid_retentar_vivo(0, SHA) is False
    assert mod._pid_retentar_vivo(-5, SHA) is False
    assert mod._pid_retentar_vivo("123", SHA) is False  # type: ignore[arg-type]


# ---------------------------------------------------------------- critério 3

def test_pedido_sem_pid_recente_nao_e_tocado(repo, popen_falso):
    arq = _escrever(_base(quando=mod.agora_iso()))
    antes = arq.read_text(encoding="utf-8")

    assert mod.retomar_retentativas_orfas(str(repo)) == 0

    assert popen_falso == []
    assert arq.read_text(encoding="utf-8") == antes


def test_pedido_sem_pid_de_dez_minutos_atras_e_redisparado(repo, popen_falso):
    antigo = (datetime.now().astimezone() - timedelta(minutes=10)).isoformat(timespec="seconds")
    arq = _escrever(_base(quando=antigo))

    assert mod.retomar_retentativas_orfas(str(repo)) == 1

    assert len(popen_falso) == 1
    dados = json.loads(arq.read_text(encoding="utf-8"))
    assert dados["pid"] == PID_NOVO
    assert dados["retomadas"] == 1
    assert dados["quando"] == antigo


# ---------------------------------------------------------------- critério 4

def test_tres_retomadas_desiste_e_avisa(repo, monkeypatch, popen_falso, avisos):
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    arq = _escrever(_base(pid=444, retomadas=3))

    assert mod.retomar_retentativas_orfas(str(repo)) == 0

    assert popen_falso == []
    assert len(avisos) == 1
    titulo, msg = avisos[0]
    assert titulo == "Push segue segurado"
    assert mod.sha7(SHA) in msg
    assert not arq.exists()


# ---------------------------------------------------------------- critério 5

def test_lock_travado_por_outro_fd_retorna_zero(repo, monkeypatch, popen_falso):
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    _escrever(_base(pid=555))  # sem o lock, isto seria redisparado
    pasta = _pasta()
    fd = os.open(pasta / ".retomada.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert mod.retomar_retentativas_orfas(str(repo)) == 0
    finally:
        os.close(fd)

    assert popen_falso == []


# ---------------------------------------------------------------- critério 6

def test_cmd_retomar_todos_uma_vez_por_git_common_dir(repo, tmp_path, monkeypatch,
                                                      capsys):
    cache = tmp_path / "cache" / "git-revisor"
    for nome, origem in (("a-1", str(repo)), ("b-2", str(repo)),
                         ("c-3", str(tmp_path / "sumiu"))):
        pasta = cache / nome
        pasta.mkdir(parents=True)
        (pasta / "origem").write_text(origem + "\n", encoding="utf-8")

    real_run = subprocess.run
    chamadas: list[tuple[list[str], str | None]] = []

    def run_falso(argv, *args, **kwargs):
        if argv[-1:] == ["retomar"]:
            chamadas.append((list(argv), kwargs.get("cwd")))
            return subprocess.CompletedProcess(argv, 0, "retomar: 0 retentativa(s) retomada(s)\n", "")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(mod.subprocess, "run", run_falso)

    assert mod.cmd_retomar(["--todos"]) == 0

    assert len(chamadas) == 1
    argv, cwd = chamadas[0]
    assert argv[1:] == [str(Path(mod.__file__).resolve()), "retomar"]
    assert cwd == str(repo)
    saida = capsys.readouterr().out
    assert saida.count(f"{repo}: retomar: 0") == 1


def test_cmd_retomar_argumento_invalido_retorna_2(capsys):
    assert mod.cmd_retomar(["x"]) == 2
    assert "uso:" in capsys.readouterr().err


def test_despachar_reconhece_retomar(repo, monkeypatch):
    chamadas = []
    monkeypatch.setattr(mod, "cmd_retomar", lambda args: chamadas.append(args) or 0)
    assert mod.despachar("retomar", ["--todos"]) == 0
    assert chamadas == [["--todos"]]


# ---------------------------------------------------------------- critério 7

def test_hook_post_commit_nao_falha_se_retomada_explodir(repo, monkeypatch):
    monkeypatch.setattr(mod, "habilitado", lambda: True)
    monkeypatch.setattr(mod, "interno", lambda: False)
    monkeypatch.setattr(mod, "faxina_se_devida", lambda topo: None)
    monkeypatch.setattr(mod, "segundo_plano_ativo", lambda: False)

    def explode(topo):
        raise RuntimeError("boom")

    monkeypatch.setattr(mod, "retomar_retentativas_orfas", explode)

    assert mod.hook_post_commit() == 0


def test_retomar_retentativas_orfas_nunca_levanta(repo, monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(mod, "_retomar_retentativas_orfas", explode)
    assert mod.retomar_retentativas_orfas(str(repo)) == 0
