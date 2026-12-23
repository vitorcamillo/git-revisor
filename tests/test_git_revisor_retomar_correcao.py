"""Retomada de correções de push em fundo órfãs (retomar_correcoes_orfas / cmd_corrigir_push)."""

from __future__ import annotations

import fcntl
import importlib.util
import json
import os
import signal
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
PID_NOVO = 515151


def _quando(minutos: float = 10) -> str:
    return (datetime.now().astimezone() - timedelta(minutes=minutos)).isoformat(
        timespec="seconds")


@pytest.fixture(autouse=True)
def _sem_env_retentativa(monkeypatch):
    monkeypatch.delenv("REVISOR_RETENTATIVA_ORIGEM", raising=False)
    monkeypatch.delenv("REVISOR_RETENTATIVA", raising=False)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """Repositório git real com um commit na branch main."""
    caminho = tmp_path / "repo"
    caminho.mkdir()
    subprocess.run(["git", "init", "-q", str(caminho)], check=True)
    subprocess.run(["git", "-C", str(caminho), "-c", "user.name=teste",
                    "-c", "user.email=teste@example.invalid",
                    "commit", "-q", "--allow-empty", "-m", "init"], check=True)
    nome = subprocess.check_output(
        ["git", "-C", str(caminho), "symbolic-ref", "--short", "HEAD"],
        text=True).strip()
    if nome != "main":
        subprocess.run(["git", "-C", str(caminho), "branch", "-m", "main"],
                       check=True)
    monkeypatch.chdir(caminho)
    return caminho


@pytest.fixture
def popen_falso(monkeypatch):
    """Intercepta Popen de retentar-push e corrigir-push; o resto segue real."""
    real = subprocess.Popen
    chamadas: list[tuple[list[str], dict]] = []

    def falso(argv, *args, **kwargs):
        if (isinstance(argv, list)
                and ({"retentar-push", "corrigir-push"} & set(argv))):
            chamadas.append((list(argv), dict(kwargs)))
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
    return mod.base_dir() / "push-fundo"


def _escrever(dados: dict, sha: str = SHA) -> Path:
    pasta = _pasta()
    pasta.mkdir(parents=True, exist_ok=True)
    arq = pasta / f"{sha}.json"
    arq.write_text(json.dumps(dados) + "\n", encoding="utf-8")
    return arq


def _base(**extra) -> dict:
    dados = {"novos": [SHA], "remote": "origin",
             "remote_ref": "refs/heads/main",
             "local_ref": "refs/heads/main", "quando": _quando(),
             "pid": 111}
    dados.update(extra)
    return dados


def _head(cwd) -> str:
    return subprocess.check_output(
        ["git", "-C", str(cwd), "rev-parse", "HEAD"], text=True).strip()


def _commit(cwd, mensagem: str) -> None:
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=teste",
                    "-c", "user.email=teste@example.invalid",
                    "commit", "-q", "--allow-empty", "-m", mensagem], check=True)


def _remote_bare(repo: Path, tmp_path: Path) -> Path:
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    subprocess.run(["git", "-C", str(bare), "symbolic-ref", "HEAD",
                    "refs/heads/main"], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin",
                    str(bare)], check=True)
    return bare


# ---------------------------------------------------------------- critério 1

def test_pid_morto_redispara_no_worktree_da_branch(
        repo, tmp_path, monkeypatch, popen_falso):
    sha = _head(repo)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "--detach"],
                   check=True)
    wt = tmp_path / "wt-branch"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q",
                    str(wt), "main"], check=True)
    arq = _escrever(_base(novos=[sha], pid=111), sha)
    quando = json.loads(arq.read_text(encoding="utf-8"))["quando"]

    assert mod.retomar_correcoes_orfas(str(repo)) == 1

    assert len(popen_falso) == 1
    argv, kwargs = popen_falso[0]
    assert argv[-2:] == ["corrigir-push", sha]
    assert Path(kwargs["cwd"]).resolve() == wt.resolve()
    dados = json.loads(arq.read_text(encoding="utf-8"))
    assert dados["pid"] == PID_NOVO
    assert dados["retomadas"] == 1
    assert dados["quando"] == quando
    assert dados["novos"] == [sha]
    log = (mod.base_dir() / "log.txt").read_text(encoding="utf-8")
    assert (f"corrigir-push {mod.sha7(sha)}: retomado após processo morto "
            "(1/3)") in log


def test_sem_worktree_preserva_pedido_mesmo_sha_em_outra_branch(
        repo, monkeypatch, popen_falso):
    sha = _head(repo)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    subprocess.run(["git", "checkout", "-q", "-b", "outra"], check=True)
    arq = _escrever(_base(novos=[sha]), sha)
    antes = arq.read_bytes()

    assert mod.retomar_correcoes_orfas(str(repo)) == 0
    assert popen_falso == []
    assert arq.read_bytes() == antes

    subprocess.run(["git", "checkout", "-q", "main"], check=True)
    assert mod.retomar_correcoes_orfas(str(repo)) == 1
    assert len(popen_falso) == 1


# ---------------------------------------------------------------- critério 2

def test_pid_vivo_do_corrigir_push_nao_e_tocado(
        repo, monkeypatch, popen_falso):
    sha = _head(repo)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(
        [sys.executable, str(_ARQUIVO.resolve()), "corrigir-push", sha]))
    arq = _escrever(_base(novos=[sha], pid=222), sha)
    antes = arq.read_text(encoding="utf-8")

    assert mod.retomar_correcoes_orfas(str(repo)) == 0

    assert popen_falso == []
    assert arq.read_text(encoding="utf-8") == antes


def test_pid_reciclado_e_redisparado(repo, monkeypatch, popen_falso):
    sha = _head(repo)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(["/usr/bin/sleep", "60"]))
    arq = _escrever(_base(novos=[sha], pid=333), sha)

    assert mod.retomar_correcoes_orfas(str(repo)) == 1

    assert len(popen_falso) == 1
    assert json.loads(arq.read_text(encoding="utf-8"))["pid"] == PID_NOVO


def test_lock_ocupado_retorna_zero(repo, monkeypatch, popen_falso):
    sha = _head(repo)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    arq = _escrever(_base(novos=[sha], pid=111), sha)
    fd = os.open(_pasta() / ".retomada.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert mod.retomar_correcoes_orfas(str(repo)) == 0
    finally:
        os.close(fd)

    assert popen_falso == []
    assert arq.exists()


def test_disparar_correcao_pid_vivo_nao_dispara_e_reciclado_dispara(
        repo, monkeypatch, popen_falso, capsys):
    sha = _head(repo)
    arq = _escrever(_base(novos=[sha], pid=444), sha)
    antes = arq.read_text(encoding="utf-8")
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(
        [sys.executable, str(_ARQUIVO.resolve()), "corrigir-push", sha]))

    assert mod.disparar_correcao_push(
        [sha], sha, "origin", "refs/heads/main", str(repo),
        "refs/heads/main") == 1
    assert popen_falso == []
    assert arq.read_text(encoding="utf-8") == antes
    assert "já está em andamento" in capsys.readouterr().out

    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(["/usr/bin/sleep", "60"]))
    assert mod.disparar_correcao_push(
        [sha], sha, "origin", "refs/heads/main", str(repo),
        "refs/heads/main") == 1
    assert len(popen_falso) == 1
    assert json.loads(arq.read_text(encoding="utf-8"))["pid"] == PID_NOVO


def test_falha_ao_gravar_pid_mata_filho(
        repo, monkeypatch, capsys):
    sha = _head(repo)
    eventos: list[str] = []

    class Filho:
        pid = PID_NOVO

        def kill(self):
            eventos.append("kill")

        def wait(self):
            eventos.append("wait")

    real = subprocess.Popen

    def popen(argv, *args, **kwargs):
        if isinstance(argv, list) and "corrigir-push" in argv:
            return Filho()
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(mod.subprocess, "Popen", popen)

    # usa a gravação real para o pedido sem PID e falha só ao gravar o PID
    real_gravar = mod._gravar_pedido

    def gravar(caminho, dados):
        if "pid" in dados:
            raise OSError("sem espaço")
        real_gravar(caminho, dados)

    monkeypatch.setattr(mod, "_gravar_pedido", gravar)
    assert mod.disparar_correcao_push(
        [sha], sha, "origin", "refs/heads/main", str(repo),
        "refs/heads/main") == 1
    assert eventos == ["kill", "wait"]
    assert not (_pasta() / f"{sha}.json").exists()
    saida = capsys.readouterr().out
    assert "não consegui iniciar a correção em segundo plano" in saida
    assert "correção rodando em segundo plano" not in saida

    # na retomada (novo=False), o pedido antigo fica preservado
    arq = _escrever(_base(novos=[sha], pid=111), sha)
    antes = arq.read_text(encoding="utf-8")
    eventos.clear()
    with (_pasta() / ".retomada.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert not mod._disparar_correcao_sob_lock(
            sha, {**{k: v for k, v in _base(novos=[sha]).items()
                     if k != "pid"}, "retomadas": 1},
            str(repo), novo=False)
    assert eventos == ["kill", "wait"]
    assert arq.read_text(encoding="utf-8") == antes


# ---------------------------------------------------------------- critério 3

@pytest.mark.parametrize("modo", ["143", "normal", "erro", "exit2"])
def test_cmd_corrigir_push_preserva_so_systemexit_143(
        repo, monkeypatch, avisos, modo):
    sha = _head(repo)
    arq = _escrever(_base(novos=[sha], pid=os.getpid()), sha)

    def fluxo(*args, **kwargs):
        if modo == "143":
            mod._sair_143(signal.SIGTERM, None)
        if modo == "normal":
            return 0
        if modo == "erro":
            raise RuntimeError("boom")
        raise SystemExit(2)

    monkeypatch.setattr(mod, "fluxo_correcao", fluxo)

    if modo == "143":
        with pytest.raises(SystemExit) as exc:
            mod.cmd_corrigir_push(sha)
        assert exc.value.code == 143
        assert arq.exists()
    elif modo == "erro":
        with pytest.raises(RuntimeError):
            mod.cmd_corrigir_push(sha)
        assert not arq.exists()
    elif modo == "exit2":
        with pytest.raises(SystemExit) as exc:
            mod.cmd_corrigir_push(sha)
        assert exc.value.code == 2
        assert not arq.exists()
    else:
        assert mod.cmd_corrigir_push(sha) == 0
        assert not arq.exists()


@pytest.mark.parametrize("novo", [True, False])
def test_pai_morre_antes_de_gravar_pid(repo, monkeypatch, popen_falso, novo):
    sha = _head(repo)
    dados = _base(novos=[sha], pid=os.getpid() + 1)
    arq = _escrever(dados, sha)
    gravar = mod._gravar_pedido

    def interromper(caminho, pedido):
        if "pid" in pedido:
            raise SystemExit(143)
        gravar(caminho, pedido)

    monkeypatch.setattr(mod, "_gravar_pedido", interromper)
    monkeypatch.setattr(mod, "fluxo_correcao",
                        lambda *a, **k: pytest.fail("filho sem PID"))
    del dados["pid"]
    with pytest.raises(SystemExit):
        mod._disparar_correcao_sob_lock(sha, dados, str(repo), novo=novo)
    assert len(popen_falso) == 1
    antes = arq.read_bytes()
    assert mod.cmd_corrigir_push(sha) == 1
    assert arq.read_bytes() == antes


def test_cmd_corrigir_push_sem_pasta_nao_cria(repo):
    sha = _head(repo)
    assert not _pasta().exists()
    assert mod.cmd_corrigir_push(sha) == 1
    assert not _pasta().exists()


def test_cmd_corrigir_push_le_pedido_sob_lock(repo, monkeypatch, avisos):
    sha = _head(repo)
    arq = _escrever(_base(novos=[sha], pid=os.getpid()), sha)
    ler = mod._ler_json
    leituras: list[Path] = []

    def ler_sob_lock(caminho):
        if caminho == arq:
            with (_pasta() / ".retomada.lock").open("a") as lock:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            leituras.append(caminho)
        return ler(caminho)

    monkeypatch.setattr(mod, "_ler_json", ler_sob_lock)
    monkeypatch.setattr(mod, "fluxo_correcao", lambda *a, **k: 0)
    assert mod.cmd_corrigir_push(sha) == 0
    assert leituras == [arq]


# ---------------------------------------------------------------- critério 4

def test_tres_retomadas_desiste_avisa_e_apaga(
        repo, monkeypatch, popen_falso, avisos):
    sha = _head(repo)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    arq = _escrever(_base(novos=[sha], pid=111, retomadas=3), sha)

    assert mod.retomar_correcoes_orfas(str(repo)) == 0

    assert popen_falso == []
    assert len(avisos) == 1
    titulo, msg = avisos[0]
    assert titulo == "Correção interrompida"
    assert mod.sha7(sha) in msg
    assert "morreu 3 vezes" in msg
    assert not arq.exists()


# ---------------------------------------------------------------- critério 5

def test_remoto_andou_avisa_rebase_e_apaga(
        repo, tmp_path, monkeypatch, popen_falso, avisos):
    bare = _remote_bare(repo, tmp_path)
    subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "main"],
                   check=True)
    _commit(repo, "local")
    c1 = _head(repo)
    outro = tmp_path / "outro"
    subprocess.run(["git", "clone", "-q", str(bare), str(outro)], check=True)
    _commit(outro, "remoto")
    subprocess.run(["git", "-C", str(outro), "push", "-q", "origin", "main"],
                   check=True)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    arq = _escrever(_base(novos=[c1], pid=111), c1)

    assert mod.retomar_correcoes_orfas(str(repo)) == 0

    assert popen_falso == []
    assert len(avisos) == 1
    titulo, msg = avisos[0]
    assert titulo == "Push ficou obsoleto"
    assert mod.sha7(c1) in msg
    assert "refs/heads/main" in msg
    assert "faça rebase" in msg
    assert not arq.exists()


def test_clone_raso_divergente_preserva_pedido(
        repo, tmp_path, monkeypatch, popen_falso, avisos):
    _commit(repo, "base")
    raso = tmp_path / "raso"
    subprocess.run(["git", "clone", "-q", "--depth=1", repo.as_uri(), str(raso)],
                   check=True)
    _commit(repo, "remoto")
    _commit(raso, "local")
    monkeypatch.chdir(raso)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    sha = _head(raso)
    arq = _escrever(_base(novos=[sha]), sha)
    antes = arq.read_bytes()

    assert mod.ancestral(_head(repo), sha, str(raso)) is None
    assert mod.retomar_correcoes_orfas(str(raso)) == 0
    assert popen_falso == [] and avisos == []
    assert arq.read_bytes() == antes


def test_clone_raso_com_ponta_ausente_nao_descarta(repo, monkeypatch):
    """Em clone raso a ponta remota pode faltar sem o remoto ter andado."""
    token = mod._ULTIMO_REMOTO_SHA.set("b" * 40)
    try:
        assert mod._remoto_desconhecido(str(repo))
        (repo / ".git" / "shallow").write_text(_head(repo) + "\n")
        assert not mod._remoto_desconhecido(str(repo))
        mod._ULTIMO_REMOTO_SHA.set(None)
        assert not mod._remoto_desconhecido(str(repo))
    finally:
        mod._ULTIMO_REMOTO_SHA.reset(token)


def test_ponta_remota_conhecida_nao_e_desconhecida(repo):
    token = mod._ULTIMO_REMOTO_SHA.set(_head(repo))
    try:
        assert not mod._remoto_desconhecido(str(repo))
    finally:
        mod._ULTIMO_REMOTO_SHA.reset(token)


def test_remoto_andou_com_commit_ja_baixado_tambem_e_obsoleto(
        repo, monkeypatch, popen_falso, avisos):
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    monkeypatch.setattr(mod, "push_ainda_vale", lambda *a: "obsoleto")
    sha = _head(repo)
    arq = _escrever(_base(novos=[sha], pid=111), sha)
    assert mod.retomar_correcoes_orfas(str(repo)) == 0
    assert popen_falso == [] and len(avisos) == 1 and not arq.exists()


def test_disparo_registra_repositorio_para_o_retomar_todos(
        repo, popen_falso):
    sha = _head(repo)
    mod.disparar_correcao_push([sha], sha, "origin", "refs/heads/main",
                               str(repo), "refs/heads/main")
    origem = mod.pasta_cache_repo(retomada=True) / "origem"
    assert Path(origem.read_text(encoding="utf-8")).resolve() == repo.resolve()


def test_ja_no_remoto_apaga_sem_aviso(
        repo, tmp_path, monkeypatch, popen_falso, avisos):
    _remote_bare(repo, tmp_path)
    sha = _head(repo)
    subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "main"],
                   check=True)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    arq = _escrever(_base(novos=[sha], pid=111), sha)

    assert mod.retomar_correcoes_orfas(str(repo)) == 0

    assert popen_falso == []
    assert avisos == []
    assert not arq.exists()


# ---------------------------------------------------------------- critério 6

def test_pedido_antigo_ou_quando_ilegivel_apaga_sem_aviso(
        repo, monkeypatch, popen_falso, avisos):
    sha = _head(repo)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    velho = (datetime.now().astimezone() - timedelta(hours=25)).isoformat(
        timespec="seconds")
    arq = _escrever(_base(novos=[sha], pid=111, quando=velho), sha)

    assert mod.retomar_correcoes_orfas(str(repo)) == 0
    assert not arq.exists()

    arq = _escrever(_base(novos=[sha], pid=111, quando="ilegível"), sha)
    assert mod.retomar_correcoes_orfas(str(repo)) == 0
    assert not arq.exists()

    assert popen_falso == []
    assert avisos == []


def test_branch_rebaseada_ou_apagada_apaga_sem_aviso(
        repo, monkeypatch, popen_falso, avisos):
    sha = _head(repo)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    arq = _escrever(_base(novos=[sha], pid=111), sha)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=teste",
                    "-c", "user.email=teste@example.invalid",
                    "commit", "-q", "--amend", "--allow-empty",
                    "-m", "reescrito"], check=True)

    assert mod.retomar_correcoes_orfas(str(repo)) == 0
    assert not arq.exists()
    assert popen_falso == []
    assert avisos == []

    sha2 = _head(repo)
    arq2 = _escrever(_base(novos=[sha2], pid=111), sha2)
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "--detach"],
                   check=True)
    subprocess.run(["git", "-C", str(repo), "branch", "-D", "main"],
                   check=True)

    assert mod.retomar_correcoes_orfas(str(repo)) == 0
    assert not arq2.exists()
    assert popen_falso == []
    assert avisos == []


def test_branch_com_commit_em_cima_avisa_e_apaga(
        repo, monkeypatch, popen_falso, avisos):
    sha = _head(repo)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    arq = _escrever(_base(novos=[sha], pid=111), sha)
    _commit(repo, "novo")

    assert mod.retomar_correcoes_orfas(str(repo)) == 0

    assert not arq.exists()
    assert popen_falso == []
    assert len(avisos) == 1
    titulo, msg = avisos[0]
    assert titulo == "Correção interrompida"
    assert mod.sha7(sha) in msg
    assert "commits novos" in msg


def test_estado_ref_local_erro_mantem_pedido(
        repo, monkeypatch, popen_falso, avisos):
    sha = _head(repo)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    monkeypatch.setattr(mod, "estado_ref_local", lambda *a: "erro")
    arq = _escrever(_base(novos=[sha], pid=111), sha)
    antes = arq.read_text(encoding="utf-8")

    assert mod.retomar_correcoes_orfas(str(repo)) == 0

    assert arq.read_text(encoding="utf-8") == antes
    assert popen_falso == []
    assert avisos == []


# ---------------------------------------------------------------- critério 7

def test_cmd_retomar_cobre_retentativa_e_correcao(
        repo, monkeypatch, popen_falso, capsys):
    sha = _head(repo)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    pasta_ret = mod.base_dir() / "retentar-push"
    pasta_ret.mkdir(parents=True, exist_ok=True)
    (pasta_ret / f"{sha}.json").write_text(
        json.dumps({"remote": "origin", "remote_ref": "refs/heads/main",
                    "local_ref": "refs/heads/main", "quando": _quando(),
                    "pid": 111}) + "\n", encoding="utf-8")
    _escrever(_base(novos=[sha], pid=111), sha)

    assert mod.cmd_retomar([]) == 0

    saida = capsys.readouterr().out
    assert "retomar: 1 retentativa(s) retomada(s)" in saida
    assert "retomar: 1 correção(ões) retomada(s)" in saida
    assert len(popen_falso) == 2
    assert sorted(call[0][-2] for call in popen_falso) == [
        "corrigir-push", "retentar-push"]


def test_retomar_correcoes_orfas_nunca_levanta(repo, monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(mod, "_retomar_correcoes_orfas", explode)
    assert mod.retomar_correcoes_orfas(str(repo)) == 0


def test_desligado_nao_retoma_correcao(repo, monkeypatch, popen_falso):
    sha = _head(repo)
    monkeypatch.setattr(mod, "habilitado", lambda: False)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    arq = _escrever(_base(novos=[sha], pid=111), sha)
    antes = arq.read_bytes()

    assert mod.retomar_correcoes_orfas(str(repo)) == 0

    assert arq.read_bytes() == antes
    assert popen_falso == []


def test_retomar_todos_uma_linha_por_repo(
        repo, tmp_path, monkeypatch, capsys):
    cache = tmp_path / "cache" / "git-revisor"
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    monkeypatch.setenv("GIT_COMMON_DIR", str(repo / ".git"))
    pasta = cache / "x"
    pasta.mkdir(parents=True)
    (pasta / "origem").write_text(str(repo) + "\n", encoding="utf-8")
    real_run = subprocess.run

    def run_falso(argv, *args, **kwargs):
        if argv[-1:] == ["retomar"]:
            return subprocess.CompletedProcess(
                argv, 0,
                "retomar: 1 retentativa(s) retomada(s)\n"
                "retomar: 1 correção(ões) retomada(s)\n", "")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(mod.subprocess, "run", run_falso)

    assert mod._retomar_todos() == 0
    saida = capsys.readouterr().out
    assert (f"{repo}: retomar: 1 retentativa(s) retomada(s); "
            "retomar: 1 correção(ões) retomada(s)") in saida


# ------------------------------------------ itens adicionais (1 a 14)

def test_pid_retentar_vivo_distingue_subcomando(monkeypatch):
    argv_ret = [sys.executable, str(_ARQUIVO.resolve()), "retentar-push", SHA]
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(argv_ret))
    assert mod._pid_retentar_vivo(PID_NOVO, SHA) is True  # padrão retentar-push
    assert mod._pid_retentar_vivo(PID_NOVO, SHA, "retentar-push") is True
    assert mod._pid_retentar_vivo(PID_NOVO, SHA, "corrigir-push") is False

    argv_cor = [sys.executable, str(_ARQUIVO.resolve()), "corrigir-push", SHA]
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(argv_cor))
    assert mod._pid_retentar_vivo(PID_NOVO, SHA, "corrigir-push") is True
    assert mod._pid_retentar_vivo(PID_NOVO, SHA) is False
    assert mod._pid_retentar_vivo(PID_NOVO, SHA, "retentar-push") is False


@pytest.mark.parametrize("conteudo", [
    {k: v for k, v in _base().items() if k != "remote"},
    _base(remote_ref=123),
    {k: v for k, v in _base().items() if k != "local_ref"},
    _base(local_ref="refs/tags/x"),
    "{json-ilegivel",
], ids=["sem-remote", "remote_ref-nao-str", "local_ref-ausente",
        "local_ref-tag", "json-ilegivel"])
def test_pedido_invalido_apagado_sem_disparo_nem_aviso(
        repo, monkeypatch, popen_falso, avisos, conteudo):
    if isinstance(conteudo, dict):
        arq = _escrever(conteudo)
    else:
        _pasta().mkdir(parents=True, exist_ok=True)
        arq = _pasta() / f"{SHA}.json"
        arq.write_text(conteudo, encoding="utf-8")

    assert mod.retomar_correcoes_orfas(str(repo)) == 0

    assert not arq.exists()
    assert popen_falso == []
    assert avisos == []


def test_pedido_sem_pid_quando_recente_intocado_antigo_disparado(
        repo, monkeypatch, popen_falso):
    sha = _head(repo)
    dados = {k: v for k, v in _base(novos=[sha], quando=_quando(0)).items()
             if k != "pid"}
    arq = _escrever(dados, sha)
    antes = arq.read_text(encoding="utf-8")

    assert mod.retomar_correcoes_orfas(str(repo)) == 0
    assert arq.read_text(encoding="utf-8") == antes
    assert popen_falso == []

    dados_antigo = {**dados, "quando": _quando(10)}
    arq.write_text(json.dumps(dados_antigo) + "\n", encoding="utf-8")
    assert mod.retomar_correcoes_orfas(str(repo)) == 1

    assert len(popen_falso) == 1
    assert popen_falso[0][0][-2:] == ["corrigir-push", sha]
    novo = json.loads(arq.read_text(encoding="utf-8"))
    assert novo["pid"] == PID_NOVO
    assert novo["retomadas"] == 1


def test_arquivo_com_nome_que_nao_e_sha_intocado(
        repo, monkeypatch, popen_falso, avisos):
    arq = _escrever(_base(), sha="abc")
    antes = arq.read_text(encoding="utf-8")

    assert mod.retomar_correcoes_orfas(str(repo)) == 0

    assert arq.exists()
    assert arq.read_text(encoding="utf-8") == antes
    assert popen_falso == []
    assert avisos == []


def test_push_ainda_vale_erro_ref_intocado(
        repo, monkeypatch, popen_falso, avisos):
    sha = _head(repo)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    monkeypatch.setattr(mod, "push_ainda_vale", lambda *a: "erro_ref")
    arq = _escrever(_base(novos=[sha], pid=111), sha)
    antes = arq.read_text(encoding="utf-8")

    assert mod.retomar_correcoes_orfas(str(repo)) == 0

    assert arq.read_text(encoding="utf-8") == antes
    assert popen_falso == []
    assert avisos == []


def test_retomadas_ilegivel_tratado_como_zero(
        repo, monkeypatch, popen_falso):
    sha = _head(repo)
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    arq = _escrever(_base(novos=[sha], pid=111, retomadas="x"), sha)

    assert mod.retomar_correcoes_orfas(str(repo)) == 1

    assert len(popen_falso) == 1
    dados = json.loads(arq.read_text(encoding="utf-8"))
    assert dados["retomadas"] == 1
    assert dados["pid"] == PID_NOVO


def test_idade_quando_s_none_ilegivel_e_iso_sem_fuso():
    assert mod._idade_quando_s(None) is None
    assert mod._idade_quando_s(123) is None
    assert mod._idade_quando_s(["2020-01-01"]) is None
    assert mod._idade_quando_s("ilegível") is None
    assert mod._idade_quando_s("2026-13-99T99:99:99") is None

    naive = (datetime.now() - timedelta(minutes=5)).isoformat(timespec="seconds")
    idade = mod._idade_quando_s(naive)
    assert idade is not None
    assert abs(idade - 300) < 5


def test_excecao_num_pedido_nao_impede_o_outro(
        repo, monkeypatch, popen_falso, avisos):
    sha_erro = "1" * 40
    sha_ok = "2" * 40
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    monkeypatch.setattr(mod, "push_ainda_vale", lambda *a: "vale")
    token = mod._ULTIMO_REMOTO_SHA.set(None)

    def estado_ref_local(ref, sha, topo):
        if sha == sha_erro:
            raise RuntimeError("boom")
        return "igual"

    monkeypatch.setattr(mod, "estado_ref_local", estado_ref_local)
    arq_erro = _escrever(_base(novos=[sha_erro], pid=111), sha_erro)
    arq_ok = _escrever(_base(novos=[sha_ok], pid=111), sha_ok)
    antes_erro = arq_erro.read_text(encoding="utf-8")

    try:
        assert mod.retomar_correcoes_orfas(str(repo)) == 1
    finally:
        mod._ULTIMO_REMOTO_SHA.reset(token)

    assert arq_erro.exists()
    assert arq_erro.read_text(encoding="utf-8") == antes_erro
    assert len(popen_falso) == 1
    assert popen_falso[0][0][-2:] == ["corrigir-push", sha_ok]
    assert json.loads(arq_ok.read_text(encoding="utf-8"))["pid"] == PID_NOVO
    assert avisos == []
    log = (mod.base_dir() / "log.txt").read_text(encoding="utf-8")
    assert "ignorado" in log
    assert arq_erro.name in log


def test_falha_popen_no_push_novo_e_na_retomada(
        repo, monkeypatch, capsys):
    sha = _head(repo)
    chamadas = []
    popen_real = subprocess.Popen

    def popen_falho(argv, *args, **kwargs):
        if isinstance(argv, list) and "corrigir-push" in argv:
            chamadas.append(list(argv))
            raise OSError("boom")
        return popen_real(argv, *args, **kwargs)

    monkeypatch.setattr(mod.subprocess, "Popen", popen_falho)

    assert mod.disparar_correcao_push(
        [sha], sha, "origin", "refs/heads/main", str(repo),
        "refs/heads/main") == 1
    saida = capsys.readouterr().out
    assert "não consegui iniciar" in saida
    assert chamadas
    assert not (_pasta() / f"{sha}.json").exists()

    chamadas.clear()
    monkeypatch.setattr(mod, "_ler_cmdline", _cmdline(None))
    arq = _escrever(_base(novos=[sha], pid=111), sha)
    antes = arq.read_text(encoding="utf-8")

    assert mod.retomar_correcoes_orfas(str(repo)) == 0

    assert chamadas
    assert arq.read_text(encoding="utf-8") == antes


def test_falha_gravar_pedido_inicial(
        repo, monkeypatch, popen_falso, capsys):
    sha = _head(repo)

    def gravar_falho(caminho, dados):
        raise OSError("sem espaço")

    monkeypatch.setattr(mod, "_gravar_pedido", gravar_falho)

    assert mod.disparar_correcao_push(
        [sha], sha, "origin", "refs/heads/main", str(repo),
        "refs/heads/main") == 1

    saida = capsys.readouterr().out
    assert "não consegui iniciar a correção em segundo plano" in saida
    assert popen_falso == []
    assert not (_pasta() / f"{sha}.json").exists()


def test_falha_abrir_log_apaga_novo_e_preserva_retomada(
        repo, monkeypatch, popen_falso):
    sha = _head(repo)
    registros = []
    monkeypatch.setattr(mod, "log", lambda msg: registros.append(msg))
    log_dir = mod.base_dir() / "log.txt"
    log_dir.mkdir(parents=True, exist_ok=True)
    _pasta().mkdir(parents=True, exist_ok=True)

    dados_novo = {"novos": [sha], "remote": "origin",
                  "remote_ref": "refs/heads/main",
                  "local_ref": "refs/heads/main", "quando": _quando()}
    assert mod._disparar_correcao_sob_lock(
        sha, dados_novo, str(repo), novo=True) is False
    assert not (_pasta() / f"{sha}.json").exists()
    assert popen_falso == []

    arq = _escrever(_base(novos=[sha], pid=111), sha)
    antes = arq.read_text(encoding="utf-8")
    with (_pasta() / ".retomada.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert mod._disparar_correcao_sob_lock(
            sha, {k: v for k, v in _base(novos=[sha]).items()
                  if k != "pid"} | {"retomadas": 1},
            str(repo), novo=False) is False
    assert arq.read_text(encoding="utf-8") == antes
    assert popen_falso == []
    assert any("não consegui abrir o log" in r for r in registros)


def test_lock_que_nao_abre_disparar_e_cmd_corrigir_push(
        repo, monkeypatch, popen_falso, capsys):
    sha = _head(repo)
    _pasta().mkdir(parents=True, exist_ok=True)
    (_pasta() / ".retomada.lock").mkdir()

    assert mod.disparar_correcao_push(
        [sha], sha, "origin", "refs/heads/main", str(repo),
        "refs/heads/main") == 1
    saida = capsys.readouterr().out
    assert "não consegui iniciar a correção em segundo plano" in saida
    assert popen_falso == []

    assert mod.cmd_corrigir_push(sha) == 1
    assert popen_falso == []


def test_registrar_origem_retomada_nao_propaga_oserror(
        repo, monkeypatch):
    registros = []
    monkeypatch.setattr(mod, "log", lambda msg: registros.append(msg))

    def cache_falho(*args, **kwargs):
        raise OSError("sem cache")

    monkeypatch.setattr(mod, "pasta_cache_repo", cache_falho)

    mod._registrar_origem_retomada(str(repo))

    assert any("não consegui registrar a origem" in r for r in registros)


def test_retomar_correcoes_orfas_devolve_zero_com_log_levantando_e_sem_pasta(
        repo, monkeypatch):
    chamou = []
    with monkeypatch.context() as m:
        def explode(*args, **kwargs):
            raise RuntimeError("boom")

        def log_falho(msg):
            chamou.append(msg)
            raise RuntimeError("log boom")

        m.setattr(mod, "_retomar_correcoes_orfas", explode)
        m.setattr(mod, "log", log_falho)
        assert mod.retomar_correcoes_orfas(str(repo)) == 0
    assert chamou and "falhou" in chamou[0]

    assert not _pasta().exists()
    assert mod.retomar_correcoes_orfas(str(repo)) == 0
    assert not _pasta().exists()
