"""Testes R19: retentativa de push não fica parada para sempre na fila.

Depois de `revisor.retentarPacienciaMin`, a retentativa tenta o push mesmo
com o lock de checks ocupado ou outro push esperando; o push leva
`REVISOR_RETENTATIVA=1` e o hook espera o lock como fundo. O commit
obsoleto (já no remoto ou não fast-forward) é detectado pelo rastreio e a
retentativa desiste, apagando o pedido e a ref presa.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

_ARQUIVO = Path(__file__).parent.parent / "git_revisor.py"
_spec = importlib.util.spec_from_file_location("git_revisor_r19", _ARQUIVO)
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """Roda git no repositório de teste e devolve o processo."""
    return subprocess.run(["git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True)


def _commit(repo: Path, arquivos: dict[str, str], mensagem: str) -> str:
    """Grava arquivos, commita com a mensagem dada e devolve o sha."""
    for relativo, conteudo in arquivos.items():
        caminho = repo / relativo
        caminho.parent.mkdir(parents=True, exist_ok=True)
        caminho.write_text(conteudo, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", mensagem)
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Repositório git temporário com o revisor desligado, como cwd."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global-config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    caminho = tmp_path / "repo"
    caminho.mkdir()
    _git(caminho, "init", "-q")
    _git(caminho, "config", "user.email", "teste@exemplo.invalid")
    _git(caminho, "config", "user.name", "Teste")
    _git(caminho, "config", "revisor.enabled", "false")
    monkeypatch.chdir(caminho)
    return caminho


class _Proc:
    """CompletedProcess mínimo para fakes de subprocess."""

    def __init__(self, returncode: int, stdout: str = "",
                 stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _gravar_git(monkeypatch: pytest.MonkeyPatch) -> tuple[list[list[str]],
                                                          list[dict]]:
    """Envolve mod.git gravando chamadas; 'push' finge sucesso.

    Devolve (chamadas não-push, pushes gravados com os argumentos e o
    `env_extra` recebido).
    """
    chamadas: list[list[str]] = []
    pushes: list[dict] = []
    real = mod.git

    def fake_git(args, cwd=None, timeout=mod.TEMPO_GIT, env_extra=None):
        if args and args[0] == "push":
            pushes.append({"args": list(args), "env_extra": env_extra})
            return _Proc(0, "", "")
        chamadas.append(list(args))
        return real(args, cwd=cwd, timeout=timeout, env_extra=env_extra)

    monkeypatch.setattr(mod, "git", fake_git)
    return chamadas, pushes


def _escrever_pedido(repo: Path, sha: str,
                     local_ref: str = "refs/heads/main") -> Path:
    """Grava o pedido de retentativa do sha."""
    pasta = mod.base_dir() / "retentar-push"
    pasta.mkdir(parents=True, exist_ok=True)
    caminho = pasta / f"{sha}.json"
    caminho.write_text(json.dumps(
        {"remote": "origem", "remote_ref": "refs/heads/main",
         "local_ref": local_ref, "quando": mod.agora_iso()}),
        encoding="utf-8")
    return caminho


def _base_e_sha(repo: Path) -> str:
    """Cria a base, muda para main e devolve o sha do commit da ponta."""
    _commit(repo, {"a.txt": "1\n"}, "feat: base")
    _git(repo, "checkout", "-q", "-b", "main")
    return _commit(repo, {"a.txt": "2\n"}, "feat: v1")


# ------------------------------------------------------------- paciência

def test_paciencia_esgotada_empurra_com_lock_ocupado(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Paciência 0 e memória ok: empurra mesmo com lock e push esperando."""
    _git(repo, "config", "revisor.retentarPacienciaMin", "0")
    sha = _base_e_sha(repo)
    pedido = _escrever_pedido(repo, sha)
    _chamadas, pushes = _gravar_git(monkeypatch)
    monkeypatch.setattr(mod, "mem_disponivel_mb", lambda: 99_999)
    monkeypatch.setattr(mod, "lock_checks_ocupado", lambda: True)
    monkeypatch.setattr(mod, "push_esperando", lambda: True)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "notificar", lambda _titulo, _msg: None)
    rc = mod.cmd_retentar_push(sha)
    assert rc == 0
    assert len(pushes) == 1
    assert pushes[0]["args"] == ["push", "origem",
                                 "refs/heads/main:refs/heads/main"]
    assert not pedido.exists()


def test_antes_da_paciencia_espera_janela(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prazo vence antes da paciência: nenhum push e rc 1."""
    _git(repo, "config", "revisor.retentarMaxH", "0.01")
    sha = _base_e_sha(repo)
    pedido = _escrever_pedido(repo, sha)
    _chamadas, pushes = _gravar_git(monkeypatch)
    monkeypatch.setattr(mod, "mem_disponivel_mb", lambda: 99_999)
    monkeypatch.setattr(mod, "lock_checks_ocupado", lambda: True)
    monkeypatch.setattr(mod, "push_esperando", lambda: False)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    relogio = {"v": 0.0}

    def fake_monotonic() -> float:
        relogio["v"] += 61.0
        return relogio["v"]

    monkeypatch.setattr(mod.time, "monotonic", fake_monotonic)
    avisos: list[tuple[str, str]] = []
    monkeypatch.setattr(mod, "notificar",
                        lambda titulo, msg: avisos.append((titulo, msg)))
    rc = mod.cmd_retentar_push(sha)
    assert rc == 1
    assert pushes == []
    assert any(titulo == "Push segue segurado" for titulo, _msg in avisos)
    assert not pedido.exists()


def test_push_leva_env_retentativa(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """O push da retentativa recebe env_extra={'REVISOR_RETENTATIVA': '1'}."""
    sha = _base_e_sha(repo)
    _escrever_pedido(repo, sha)
    _chamadas, pushes = _gravar_git(monkeypatch)
    monkeypatch.setattr(mod, "mem_disponivel_mb", lambda: 99_999)
    monkeypatch.setattr(mod, "lock_checks_ocupado", lambda: False)
    monkeypatch.setattr(mod, "push_esperando", lambda: False)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "notificar", lambda _titulo, _msg: None)
    assert mod.cmd_retentar_push(sha) == 0
    assert len(pushes) == 1
    assert pushes[0]["env_extra"] == {"REVISOR_RETENTATIVA": "1"}


# -------------------------------------------------- commit obsoleto

def test_ja_no_remoto_desiste_sem_push(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rastreio do remoto contém o sha (descendente): rc 0 sem push."""
    sha = _base_e_sha(repo)
    _git(repo, "checkout", "-q", "-b", "outra")
    descendente = _commit(repo, {"a.txt": "3\n"}, "feat: descendente")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "update-ref", "refs/remotes/origem/main", descendente)
    pedido = _escrever_pedido(repo, sha)
    _chamadas, pushes = _gravar_git(monkeypatch)
    monkeypatch.setattr(mod, "mem_disponivel_mb", lambda: 99_999)
    monkeypatch.setattr(mod, "lock_checks_ocupado", lambda: False)
    monkeypatch.setattr(mod, "push_esperando", lambda: False)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "notificar", lambda _titulo, _msg: None)
    assert mod.cmd_retentar_push(sha) == 0
    assert pushes == []
    assert not pedido.exists()


def test_nao_fast_forward_notifica_obsoleto(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rastreio fora da linha do sha: rc 1, notifica e apaga o pedido."""
    sha = _base_e_sha(repo)
    _git(repo, "checkout", "-q", "-b", "outra", "HEAD~1")
    fora = _commit(repo, {"a.txt": "3\n"}, "feat: fora da linha")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "update-ref", "refs/remotes/origem/main", fora)
    pedido = _escrever_pedido(repo, sha)
    _chamadas, pushes = _gravar_git(monkeypatch)
    monkeypatch.setattr(mod, "mem_disponivel_mb", lambda: 99_999)
    monkeypatch.setattr(mod, "lock_checks_ocupado", lambda: False)
    monkeypatch.setattr(mod, "push_esperando", lambda: False)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    avisos: list[tuple[str, str]] = []
    monkeypatch.setattr(mod, "notificar",
                        lambda titulo, msg: avisos.append((titulo, msg)))
    assert mod.cmd_retentar_push(sha) == 1
    assert pushes == []
    assert any(titulo == "Push ficou obsoleto" for titulo, _msg in avisos)
    assert not pedido.exists()


def test_destacado_obsoleto_apaga_ref_presa(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pedido em HEAD destacado obsoleto: a ref presa é removida no fim."""
    sha = _base_e_sha(repo)
    _git(repo, "checkout", "-q", "-b", "outra", "HEAD~1")
    fora = _commit(repo, {"a.txt": "3\n"}, "feat: fora da linha")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "update-ref", "refs/remotes/origem/main", fora)
    ref_presa = f"refs/revisor/retentar/{sha}"
    _git(repo, "update-ref", ref_presa, sha)
    pedido = _escrever_pedido(repo, sha, local_ref=sha)
    _chamadas, pushes = _gravar_git(monkeypatch)
    monkeypatch.setattr(mod, "mem_disponivel_mb", lambda: 99_999)
    monkeypatch.setattr(mod, "lock_checks_ocupado", lambda: False)
    monkeypatch.setattr(mod, "push_esperando", lambda: False)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "notificar", lambda _titulo, _msg: None)
    assert mod.cmd_retentar_push(sha) == 1
    assert pushes == []
    assert not pedido.exists()
    solta = subprocess.run(
        ["git", "rev-parse", "-q", "--verify", ref_presa],
        cwd=repo, check=False, capture_output=True, text=True)
    assert solta.returncode != 0


# --------------------------------------------------------- despacho do hook

def test_hook_retentativa_nao_e_primeiro_plano(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """REVISOR_RETENTATIVA=1 (e trava segura) rodam como fundo."""
    monkeypatch.delenv("REVISOR_TRAVA_SEGURA", raising=False)
    monkeypatch.delenv("REVISOR_RETENTATIVA", raising=False)
    assert mod.push_em_primeiro_plano() is True
    monkeypatch.setenv("REVISOR_RETENTATIVA", "1")
    assert mod.push_em_primeiro_plano() is False
    monkeypatch.delenv("REVISOR_RETENTATIVA")
    monkeypatch.setenv("REVISOR_TRAVA_SEGURA", "1")
    assert mod.push_em_primeiro_plano() is False
    monkeypatch.setattr(mod, "_PUSH_PRIMEIRO_PLANO", False)
    assert mod.espera_checks() == mod.TEMPO_ESPERA_CHECK
