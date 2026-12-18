"""Testes R19: retentativa de push não fica parada para sempre na fila.

Depois de `revisor.retentarPacienciaMin`, a retentativa tenta o push mesmo
com o lock de checks ocupado ou outro push esperando; o push leva
`REVISOR_RETENTATIVA=1` e o hook espera o lock como fundo. O commit
obsoleto é detectado perguntando ao REMOTO (`ls-remote`): já presente (igual
ou ancestral) desiste sem push; remoto que andou e tornou o push não
fast-forward notifica "Push ficou obsoleto" e desiste. Consulta incerta não
descarta o pedido.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from datetime import datetime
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


@pytest.fixture()
def remoto(repo: Path, tmp_path: Path) -> Path:
    """Remoto bare real, com nome contendo `/` de propósito."""
    bare = tmp_path / "remoto.git"
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    _git(repo, "remote", "add", "equipe/origem", str(bare))
    return bare


class _Proc:
    """CompletedProcess mínimo para fakes de subprocess."""

    def __init__(self, returncode: int, stdout: str = "",
                 stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _gravar_git(monkeypatch: pytest.MonkeyPatch) -> tuple[list[list[str]],
                                                          list[dict]]:
    """Envolve mod.git gravando chamadas; só 'push' finge sucesso.

    `ls-remote` e `merge-base` são reais: é deles que a retentativa decide.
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
                     local_ref: str = "refs/heads/main",
                     remote: str = "origem") -> Path:
    """Grava o pedido de retentativa do sha."""
    pasta = mod.base_dir() / "retentar-push"
    pasta.mkdir(parents=True, exist_ok=True)
    caminho = pasta / f"{sha}.json"
    caminho.write_text(json.dumps(
        {"pid": os.getpid(), "remote": remote, "remote_ref": "refs/heads/main",
         "local_ref": local_ref, "quando": mod.agora_iso()}),
        encoding="utf-8")
    return caminho


def _base_e_sha(repo: Path) -> str:
    """Cria a base, muda para main e devolve o sha do commit da ponta."""
    _commit(repo, {"a.txt": "1\n"}, "feat: base")
    _git(repo, "checkout", "-q", "-b", "main")
    return _commit(repo, {"a.txt": "2\n"}, "feat: v1")


def _condicoes_livres(monkeypatch: pytest.MonkeyPatch) -> None:
    """Memória, lock e fila livres; sono e aviso de desktop falsos."""
    monkeypatch.setattr(mod, "mem_disponivel_mb", lambda: 99_999)
    monkeypatch.setattr(mod, "lock_checks_ocupado", lambda: False)
    monkeypatch.setattr(mod, "push_esperando", lambda: False)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "notificar", lambda _titulo, _msg: None)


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
                                 f"{sha}:refs/heads/main"]
    assert not pedido.exists()


def test_antes_da_paciencia_espera_janela(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prazo vence antes da paciência: nenhum push e rc 1.

    O relógio falso avança DENTRO do `sleep`; `monotonic` só devolve o
    valor atual. Assim o laço espera de verdade as janelas de 60 s.
    """
    _git(repo, "config", "revisor.retentarMaxH", "0.05")  # 3 min < 10 min
    sha = _base_e_sha(repo)
    pedido = _escrever_pedido(repo, sha)
    _chamadas, pushes = _gravar_git(monkeypatch)
    monkeypatch.setattr(mod, "mem_disponivel_mb", lambda: 99_999)
    chamadas_lock = {"n": 0}

    def lock_ocupado() -> bool:
        chamadas_lock["n"] += 1
        return True

    monkeypatch.setattr(mod, "lock_checks_ocupado", lock_ocupado)
    monkeypatch.setattr(mod, "push_esperando", lambda: False)
    relogio = {"v": 0.0}

    def fake_monotonic() -> float:
        return relogio["v"]

    def fake_sleep(segundos: float) -> None:
        relogio["v"] += segundos

    monkeypatch.setattr(mod.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(mod.time, "sleep", fake_sleep)
    avisos: list[tuple[str, str]] = []
    monkeypatch.setattr(mod, "notificar",
                        lambda titulo, msg: avisos.append((titulo, msg)))
    rc = mod.cmd_retentar_push(sha)
    assert rc == 1
    assert pushes == []
    assert chamadas_lock["n"] >= 1
    assert any(titulo == "Push segue segurado" for titulo, _msg in avisos)
    assert not pedido.exists()


def test_push_leva_env_retentativa_e_desde(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """O push leva REVISOR_RETENTATIVA=1 e REVISOR_FILA_DESDE do pedido."""
    sha = _base_e_sha(repo)
    pedido = _escrever_pedido(repo, sha)
    quando = json.loads(pedido.read_text(encoding="utf-8"))["quando"]
    desde_pedido = datetime.fromisoformat(quando).timestamp()
    _chamadas, pushes = _gravar_git(monkeypatch)
    _condicoes_livres(monkeypatch)
    assert mod.cmd_retentar_push(sha) == 0
    assert len(pushes) == 1
    env = pushes[0]["env_extra"]
    assert env["REVISOR_RETENTATIVA"] == "1"
    assert abs(float(env["REVISOR_FILA_DESDE"]) - desde_pedido) <= 1


# -------------------------------------------------- commit obsoleto

def test_ja_no_remoto_desiste_sem_push(
        repo: Path, monkeypatch: pytest.MonkeyPatch, remoto: Path) -> None:
    """Remoto (ls-remote) já contém um descendente do sha: rc 0 sem push."""
    sha = _base_e_sha(repo)
    _git(repo, "checkout", "-q", "-b", "outra")
    descendente = _commit(repo, {"a.txt": "3\n"}, "feat: descendente")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "push", "-q", "equipe/origem",
         f"{descendente}:refs/heads/main")
    pedido = _escrever_pedido(repo, sha, remote="equipe/origem")
    _chamadas, pushes = _gravar_git(monkeypatch)
    _condicoes_livres(monkeypatch)
    assert mod.cmd_retentar_push(sha) == 0
    assert pushes == []
    assert not pedido.exists()


def test_nao_fast_forward_notifica_obsoleto(
        repo: Path, monkeypatch: pytest.MonkeyPatch, remoto: Path) -> None:
    """Remoto andou fora da linha do sha: rc 1, aviso e pedido apagado."""
    sha = _base_e_sha(repo)
    _git(repo, "checkout", "-q", "-b", "outra", "HEAD~1")
    fora = _commit(repo, {"a.txt": "3\n"}, "feat: fora da linha")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "push", "-q", "equipe/origem", f"{fora}:refs/heads/main")
    pedido = _escrever_pedido(repo, sha, remote="equipe/origem")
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
        repo: Path, monkeypatch: pytest.MonkeyPatch, remoto: Path) -> None:
    """Pedido em HEAD destacado obsoleto: a ref presa é removida no fim."""
    sha = _base_e_sha(repo)
    _git(repo, "checkout", "-q", "-b", "outra", "HEAD~1")
    fora = _commit(repo, {"a.txt": "3\n"}, "feat: fora da linha")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "push", "-q", "equipe/origem", f"{fora}:refs/heads/main")
    ref_presa = f"refs/revisor/retentar/{sha}"
    _git(repo, "update-ref", ref_presa, sha)
    pedido = _escrever_pedido(repo, sha, local_ref=sha,
                              remote="equipe/origem")
    _chamadas, pushes = _gravar_git(monkeypatch)
    _condicoes_livres(monkeypatch)
    assert mod.cmd_retentar_push(sha) == 1
    assert pushes == []
    assert not pedido.exists()
    solta = subprocess.run(
        ["git", "rev-parse", "-q", "--verify", ref_presa],
        cwd=repo, check=False, capture_output=True, text=True)
    assert solta.returncode != 0


@pytest.mark.parametrize("falha", ["erro", "timeout"])
def test_ls_remote_falha_segue_push(repo, remoto, monkeypatch, falha):
    sha = _base_e_sha(repo)
    pedido = _escrever_pedido(repo, sha, remote="equipe/origem")
    _, pushes = _gravar_git(monkeypatch)
    real = mod.git
    consultas = []

    def fake_git(args, **kwargs):
        if args[0] == "ls-remote":
            consultas.append(args)
            if falha == "timeout":
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return subprocess.CompletedProcess(args, 1, "", "erro")
        return real(args, **kwargs)

    monkeypatch.setattr(mod, "git", fake_git)
    _condicoes_livres(monkeypatch)
    assert mod.cmd_retentar_push(sha) == 0
    assert consultas == [["ls-remote", "--", str(remoto), "refs/heads/main"]]
    assert [p["args"] for p in pushes] == [
        ["push", "equipe/origem", f"{sha}:refs/heads/main"]]
    assert not pedido.exists()


def test_merge_base_incerto_nao_descarta(
        repo: Path, monkeypatch: pytest.MonkeyPatch, remoto: Path) -> None:
    """merge-base incerto (None) não descarta: push gravado, rc 0, sem aviso."""
    sha = _base_e_sha(repo)
    _git(repo, "checkout", "-q", "-b", "outra", "HEAD~1")
    fora = _commit(repo, {"a.txt": "3\n"}, "feat: fora da linha")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "push", "-q", "equipe/origem", f"{fora}:refs/heads/main")
    pedido = _escrever_pedido(repo, sha, remote="equipe/origem")
    _chamadas, pushes = _gravar_git(monkeypatch)
    monkeypatch.setattr(mod, "ancestral", lambda _a, _b, _topo: None)
    monkeypatch.setattr(mod, "mem_disponivel_mb", lambda: 99_999)
    monkeypatch.setattr(mod, "lock_checks_ocupado", lambda: False)
    monkeypatch.setattr(mod, "push_esperando", lambda: False)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    avisos: list[tuple[str, str]] = []
    monkeypatch.setattr(mod, "notificar",
                        lambda titulo, msg: avisos.append((titulo, msg)))
    assert mod.cmd_retentar_push(sha) == 0
    assert len(pushes) == 1
    assert not any(titulo == "Push ficou obsoleto" for titulo, _msg in avisos)
    assert not pedido.exists()


def test_retentativa_preserva_branch_e_destino(repo, remoto, monkeypatch):
    sha = _base_e_sha(repo)
    _git(repo, "config", "branch.main.remote", "outro")
    _git(repo, "config", "branch.main.merge", "refs/heads/main")
    pedido = _escrever_pedido(repo, sha, remote="equipe/origem")
    destino = "refs/heads/publicacao"
    pedido.write_text(json.dumps({**json.loads(pedido.read_text()), "remote_ref": destino}))
    _, pushes = _gravar_git(monkeypatch)
    _condicoes_livres(monkeypatch)
    assert mod.cmd_retentar_push(sha) == 0
    for chave, valor in pushes[0]["env_extra"].items():
        monkeypatch.setenv(chave, valor)
    refs = mod.refs_do_push_completo(f"{sha} {sha} {destino} {'0' * 40}")
    assert refs[0][3] == "refs/heads/main"
    assert mod.resolver_ref_local(refs[0][3], sha, str(repo)) == "refs/heads/main"

    def corrigir(*args, **kwargs):
        _commit(repo, {"a.txt": "corrigido"}, "fix: ajuste")
        return 0

    monkeypatch.setattr(mod, "fluxo_correcao", corrigir)
    monkeypatch.setattr(mod, "correcao_push_fundo", lambda: False)
    mod.caminho_correcao_push([sha], sha, "", str(repo), "equipe/origem",
                             destino, refs[0][3])
    novo = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert novo != sha
    assert pushes[1]["args"] == ["push", "equipe/origem", f"{novo}:{destino}"]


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


@pytest.mark.parametrize("divergente", [False, True])
def test_destino_de_push_aceita_fast_forward(repo, remoto, monkeypatch, divergente):
    sha = _base_e_sha(repo)
    fetch = sha
    if divergente:
        _git(repo, "checkout", "-qb", "outra", "HEAD~1")
        fetch = _commit(repo, {"a.txt": "3\n"}, "feat: outra")
        _git(repo, "checkout", "-q", "main")
    _git(repo, "push", "-q", "equipe/origem", f"{fetch}:refs/heads/main")
    destino = str(remoto.parent / "destino.git")
    _git(repo, "init", "-q", "--bare", destino)
    _git(repo, "remote", "set-url", "--push", "equipe/origem", destino)
    _git(repo, "push", "-q", "equipe/origem", "HEAD~1:refs/heads/main")
    _escrever_pedido(repo, sha, remote="equipe/origem")
    _, pushes = _gravar_git(monkeypatch)
    _condicoes_livres(monkeypatch)
    assert mod.sha_remoto("equipe/origem", "refs/heads/main", str(repo)) == _git(
        repo, "rev-parse", "HEAD~1").stdout.strip()
    assert mod.cmd_retentar_push(sha) == 0
    assert len(pushes) == 1


def test_ancestralidade_inconclusiva(repo, monkeypatch):
    sha = _base_e_sha(repo)
    _escrever_pedido(repo, sha)
    _, pushes = _gravar_git(monkeypatch)
    _condicoes_livres(monkeypatch)
    monkeypatch.setattr(mod, "sha_remoto", lambda *_: "a" * 40)
    monkeypatch.setattr(mod, "ancestral", lambda a, b, topo: None if a == sha else False)
    assert mod.cmd_retentar_push(sha) == 0
    assert len(pushes) == 1


def test_branch_avanca_durante_consulta(repo, monkeypatch):
    sha = _base_e_sha(repo)
    _escrever_pedido(repo, sha)
    _, pushes = _gravar_git(monkeypatch)
    _condicoes_livres(monkeypatch)

    def consulta(*args):
        _commit(repo, {"a.txt": "3\n"}, "feat: avanço")

    monkeypatch.setattr(mod, "sha_remoto", consulta)
    assert mod.cmd_retentar_push(sha) == 0
    assert not pushes


@pytest.mark.parametrize("branch_atual,enviado", [("main", True),
                                                  ("feature", False),
                                                  ("troca", False)])
def test_correcao_da_retentativa_so_vai_da_branch_do_pedido(
        repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        branch_atual: str, enviado: bool) -> None:
    """Correção que entrou em outra branch (mesmo descendente) não é enviada."""
    remoto = tmp_path / "remoto-corr.git"
    _git(tmp_path, "init", "-q", "--bare", str(remoto))
    _git(repo, "remote", "add", "corr", str(remoto))
    _git(repo, "checkout", "-q", "-B", "main")
    _commit(repo, {"a.txt": "1\n"}, "feat: a")
    _git(repo, "push", "-q", "corr", "HEAD:refs/heads/main")
    ruim = _commit(repo, {"a.txt": "2\n"}, "feat: b")
    _git(repo, "checkout", "-q", "-B", branch_atual)

    _git(repo, "config", "revisor.autopush", "true")
    _git(repo, "checkout", "-q", "--detach")
    novo = _commit(repo, {"a.txt": "3\n"}, "fix: ajuste")
    _git(repo, "checkout", "-q", branch_atual)
    monkeypatch.setattr(mod, "retomar_tentativa", lambda *_: novo)
    monkeypatch.setattr(mod, "esta_aprovado", lambda sha: sha == novo)
    monkeypatch.setattr(mod, "autopush", lambda *_: pytest.fail("push antecipado"))
    if branch_atual == "troca":
        git_out = mod.git_out

        def trocar(args, **kwargs):
            valor = git_out(args, **kwargs)
            if args == ["rev-parse", "HEAD"] and valor == novo:
                _git(repo, "checkout", "-q", "main")
            return valor

        monkeypatch.setattr(mod, "git_out", trocar)
    monkeypatch.setenv("REVISOR_RETENTATIVA", "1")
    monkeypatch.setenv("REVISOR_RETENTATIVA_ORIGEM", f"{ruim}:refs/heads/main")
    rc = mod.corrigir_no_push([ruim], ruim, "rel", str(repo),
                              remote="corr", remote_ref="refs/heads/main")
    assert rc == 1
    no_remoto = _git(remoto, "rev-parse", "refs/heads/main").stdout.strip()
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert mod.autopush_ativo()
    assert head == (ruim if branch_atual == "troca" else novo)
    assert no_remoto == (novo if enviado else _git(repo, "rev-parse", ruim + "^").stdout.strip())
