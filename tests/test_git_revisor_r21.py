"""Testes R21: reconferência do remoto depois de espera longa no push.

Um push que esperou mais de 30 s pelo lock de revisão ou de checks confere
de novo o remoto: se o commit já está publicado, libera sem check; se o
remoto andou e o push ficou não fast-forward, bloqueia com PUSH_OBSOLETO
sem gravar reprovação nem corrigir; se a branch da retentativa andou,
bloqueia com PUSH_SUBSTITUIDO. Push forçado não é barrado e consulta
incerta segue como hoje (`push_ainda_vale`). `retentar-push` reconhece os
marcadores e `git revisor status` mostra a fila do lock de checks.
"""
from __future__ import annotations

import contextlib
import fcntl
import importlib.util
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

_ARQUIVO = Path(__file__).parent.parent / "git_revisor.py"
_spec = importlib.util.spec_from_file_location("git_revisor_r21", _ARQUIVO)
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """Roda git no repositório de teste e devolve o processo."""
    return subprocess.run(["git", *args], cwd=cwd, check=True, env=mod.env_limpo(),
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


def _proibido(nome: str):
    """Função que falha o teste se for chamada."""
    def _chamada(*_args: object, **_kwargs: object):
        raise AssertionError(f"{nome} não deveria ser chamado")
    return _chamada


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Repositório git temporário em main, estado isolado em tmp_path."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global-config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for variavel in (mod.ENV_RESULTADO_PUSH, "REVISOR_FILA_DESDE", "REVISOR_RETENTATIVA",
                     "REVISOR_RETENTATIVA_ORIGEM", "REVISOR_TRAVA_SEGURA",
                     "REVISOR_SEM_CORRECAO", "REVISOR_PULAR"):
        monkeypatch.delenv(variavel, raising=False)
    caminho = tmp_path / "repo"
    caminho.mkdir()
    _git(caminho, "init", "-q", "-b", "main")
    _git(caminho, "config", "user.email", "teste@exemplo.invalid")
    _git(caminho, "config", "user.name", "Teste")
    _git(caminho, "config", "revisor.enabled", "true")
    _git(caminho, "config", "revisor.ordem", "check-primeiro")
    _git(caminho, "config", "revisor.cacheChecks", "false")
    _git(caminho, "config", "revisor.worktreePersistente", "false")
    monkeypatch.chdir(caminho)
    return caminho


@pytest.fixture()
def remoto(repo: Path, tmp_path: Path) -> Path:
    """Remoto bare local chamado `origin`."""
    bare = tmp_path / "remoto.git"
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    _git(repo, "remote", "add", "origin", str(bare))
    return bare


def _base_e_local(repo: Path) -> tuple[str, str]:
    """Base publicada em origin/main e commit local novo sobre ela."""
    base = _commit(repo, {"a.txt": "base\n"}, "feat: base")
    _git(repo, "push", "-q", "origin", "main")
    local = _commit(repo, {"b.txt": "novo\n"}, "feat: local")
    return base, local


def _remoto_fora_da_linha(repo: Path, base: str) -> str:
    """Publica em origin/main um commit divergente da base; volta a main."""
    _git(repo, "checkout", "-q", "-b", "outra", base)
    fora = _commit(repo, {"fora.txt": "fora\n"}, "feat: fora da linha")
    _git(repo, "push", "-q", "origin", "outra:refs/heads/main")
    _git(repo, "checkout", "-q", "main")
    return fora


def _configurar_check_sentinela(repo: Path, tmp_path: Path) -> Path:
    """Configura um check que cria um arquivo-sentinela e devolve o caminho."""
    sentinela = tmp_path / "check-rodou"
    script = tmp_path / "check.sh"
    script.write_text(f"#!/bin/sh\ntouch '{sentinela}'\n", encoding="utf-8")
    script.chmod(0o755)
    _git(repo, "config", "revisor.check", f"sh {script}")
    return sentinela


def _falso_tempo(monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    """Relógio monotônico controlável."""
    relogio = {"t": 1000.0}
    monkeypatch.setattr(mod.time, "monotonic", lambda: relogio["t"])
    return relogio


def _trava_fake(monkeypatch: pytest.MonkeyPatch, relogio: dict[str, float],
                avancar: float) -> None:
    """Faz `trava` ganhar o lock avançando o relógio `avancar` segundos."""
    @contextlib.contextmanager
    def fake(timeout_s=None, arquivo=None):
        relogio["t"] += avancar
        yield True
    monkeypatch.setattr(mod, "trava", fake)


def _trava_checks_fake(monkeypatch: pytest.MonkeyPatch,
                       relogio: dict[str, float], avancar: float) -> None:
    """Faz `trava_checks` ganhar a vaga avançando o relógio."""
    @contextlib.contextmanager
    def fake(cede=False):
        relogio["t"] += avancar
        yield True
    monkeypatch.setattr(mod, "trava_checks", fake)


def _mocks_push(monkeypatch: pytest.MonkeyPatch,
                avisos: list[tuple[str, str]] | None = None) -> None:
    """Gitleaks ok, sem notificação/QA/suíte em fundo, sem autorrevisão."""
    monkeypatch.setattr(mod, "gitleaks_intervalo", lambda *a, **k: 0)
    if avisos is None:
        monkeypatch.setattr(mod, "notificar", lambda *a, **k: None)
    else:
        monkeypatch.setattr(
            mod, "notificar",
            lambda titulo, msg: avisos.append((titulo, msg)))
    monkeypatch.setattr(mod, "disparar_suite_fundo_se_preciso",
                        lambda *a, **k: None)
    monkeypatch.setattr(mod, "disparar_qa", lambda *a, **k: None)
    monkeypatch.setattr(mod, "autorrevisao", lambda *a, **k: False)


def _aprova_ia(monkeypatch: pytest.MonkeyPatch) -> None:
    """Revisão por IA simulada aprovando."""
    monkeypatch.setattr(
        mod, "revisar_diff",
        lambda *a, **k: ("APROVADO", "ok\n--- codex-ask: x", {"codex"}))


def _entrada(local_ref: str, local_sha: str, remote_ref: str,
             remote_sha: str) -> str:
    """Linha de stdin do pre-push."""
    return f"{local_ref} {local_sha} {remote_ref} {remote_sha}\n"


def _escrever_pedido(repo: Path, sha: str, local_ref: str = "refs/heads/main",
                     remote: str = "origin") -> Path:
    """Grava pedido de retentativa em retentar-push/."""
    pasta = mod.base_dir() / "retentar-push"
    pasta.mkdir(parents=True, exist_ok=True)
    caminho = pasta / f"{sha}.json"
    caminho.write_text(json.dumps(
        {"pid": os.getpid(), "remote": remote, "remote_ref": "refs/heads/main",
         "local_ref": local_ref, "quando": mod.agora_iso()}),
        encoding="utf-8")
    return caminho


def _condicoes_retentar_livres(monkeypatch: pytest.MonkeyPatch) -> None:
    """Memória/lock/fila livres e sono/notificação falsos na retentativa."""
    monkeypatch.setattr(mod, "mem_disponivel_mb", lambda: 99_999)
    monkeypatch.setattr(mod, "lock_checks_ocupado", lambda: False)
    monkeypatch.setattr(mod, "push_esperando", lambda: False)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "notificar", lambda *a, **k: None)


# ------------------------------------------------------------- critérios 1-2

def test_criterio1_obsoleto_bloqueia_sem_check_nem_ia(
        repo: Path, remoto: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture) -> None:
    """Espera >30 s e remoto divergente: rc 1, PUSH_OBSOLETO, sem check/IA."""
    base, local = _base_e_local(repo)
    fora = _remoto_fora_da_linha(repo, base)
    sentinela = _configurar_check_sentinela(repo, remoto.parent)
    monkeypatch.setattr(mod, "sha_remoto", lambda *a: fora)
    relogio = _falso_tempo(monkeypatch)
    _trava_checks_fake(monkeypatch, relogio, 31.0)
    _mocks_push(monkeypatch)
    monkeypatch.setattr(mod, "revisar_diff", _proibido("revisar_diff"))
    monkeypatch.setattr(mod, "caminho_correcao_push",
                        _proibido("caminho_correcao_push"))
    rc = mod.hook_pre_push(
        "origin", str(remoto),
        _entrada("refs/heads/main", local, "refs/heads/main", base))
    saida = capsys.readouterr().out
    assert rc == 1
    assert mod.PUSH_OBSOLETO in saida
    assert "push obsoleto: origin refs/heads/main andou para" in saida
    assert not sentinela.exists()


def test_criterio2_obsoleto_nao_grava_relatorio_nem_corrige(
        repo: Path, remoto: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Mesmo cenário: nenhum relatório para o commit e nenhuma correção."""
    base, local = _base_e_local(repo)
    fora = _remoto_fora_da_linha(repo, base)
    _configurar_check_sentinela(repo, remoto.parent)
    monkeypatch.setattr(mod, "sha_remoto", lambda *a: fora)
    relogio = _falso_tempo(monkeypatch)
    _trava_fake(monkeypatch, relogio, 31.0)
    _mocks_push(monkeypatch)
    monkeypatch.setattr(mod, "revisar_diff", _proibido("revisar_diff"))
    monkeypatch.setattr(mod, "caminho_correcao_push",
                        _proibido("caminho_correcao_push"))
    monkeypatch.setattr(mod, "disparar_correcao_push",
                        _proibido("disparar_correcao_push"))
    monkeypatch.setattr(mod, "corrigir_no_push",
                        _proibido("corrigir_no_push"))
    rc = mod.hook_pre_push(
        "origin", str(remoto),
        _entrada("refs/heads/main", local, "refs/heads/main", base))
    assert rc == 1
    assert mod.ler_relatorio(local) is None
    relatorios = mod.base_dir() / "relatorios"
    assert not relatorios.exists() or not any(
        arq.name == local for arq in relatorios.iterdir())
    assert not (mod.base_dir() / "push-fundo").exists()
    assert not (mod.base_dir() / "retentar-push").exists()


# --------------------------------------------------------------- critério 3

@pytest.mark.parametrize("igual", [True, False])
def test_criterio3_ja_no_remoto_sai_zero_sem_check(
        repo: Path, remoto: Path, monkeypatch: pytest.MonkeyPatch,
        igual: bool) -> None:
    """Esperou e o commit já está no remoto (igual ou ancestral): rc 0."""
    base, local = _base_e_local(repo)
    if igual:
        alvo_remoto = local
    else:
        _git(repo, "checkout", "-q", "-b", "descendente", local)
        alvo_remoto = _commit(repo, {"c.txt": "desc\n"}, "feat: descendente")
        _git(repo, "checkout", "-q", "main")
    sentinela = _configurar_check_sentinela(repo, remoto.parent)
    monkeypatch.setattr(mod, "sha_remoto", lambda *a: alvo_remoto)
    relogio = _falso_tempo(monkeypatch)
    _trava_fake(monkeypatch, relogio, 31.0)
    _trava_checks_fake(monkeypatch, relogio, 0.0)
    _mocks_push(monkeypatch)
    monkeypatch.setattr(mod, "rodar_checks", _proibido("rodar_checks"))
    monkeypatch.setattr(mod, "revisar_diff", _proibido("revisar_diff"))
    rc = mod.hook_pre_push(
        "origin", str(remoto),
        _entrada("refs/heads/main", local, "refs/heads/main", base))
    assert rc == 0
    assert not sentinela.exists()


# --------------------------------------------------------------- critério 4

def test_criterio4_branch_andou_sai_substituido_e_apaga_pedido(
        repo: Path, remoto: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture) -> None:
    """Branch anda durante a espera: PUSH_SUBSTITUIDO no hook e no retentar."""
    base, local = _base_e_local(repo)
    sentinela = _configurar_check_sentinela(repo, remoto.parent)
    relogio = _falso_tempo(monkeypatch)
    avisos: list[tuple[str, str]] = []
    _mocks_push(monkeypatch, avisos)
    monkeypatch.setattr(mod, "revisar_diff", _proibido("revisar_diff"))
    monkeypatch.setenv("REVISOR_RETENTATIVA", "1")
    monkeypatch.setenv("REVISOR_RETENTATIVA_ORIGEM",
                       f"{local}:refs/heads/main")

    @contextlib.contextmanager
    def trava_que_move(timeout_s=None, arquivo=None):
        relogio["t"] += 31.0
        _commit(repo, {"m.txt": "andou\n"}, "feat: branch andou na espera")
        yield True

    monkeypatch.setattr(mod, "trava", trava_que_move)
    rc = mod.hook_pre_push(
        "origin", str(remoto),
        _entrada("refs/heads/main", local, "refs/heads/main", base))
    saida = capsys.readouterr().out
    assert rc == 1
    assert mod.PUSH_SUBSTITUIDO in saida
    assert not sentinela.exists()
    assert mod.ler_relatorio(local) is None
    assert not any(titulo == "Push ficou obsoleto" for titulo, _ in avisos)
    assert not any(titulo == "Push ainda bloqueado" for titulo, _ in avisos)

    # retentar-push reconhece o marcador: rc 0, sem notificação, apaga pedido
    monkeypatch.delenv("REVISOR_RETENTATIVA", raising=False)
    monkeypatch.delenv("REVISOR_RETENTATIVA_ORIGEM", raising=False)
    _git(repo, "checkout", "-q", "-B", "main", "HEAD")
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    pedido = _escrever_pedido(repo, sha)
    real_git = mod.git
    pushes: list[list[str]] = []

    def fake_git(args, **kwargs):
        if args and args[0] == "push":
            pushes.append(list(args))
            canal = (kwargs.get("env_extra") or {}).get(mod.ENV_RESULTADO_PUSH)
            if canal:
                Path(canal).write_text(mod.PUSH_SUBSTITUIDO + "\n", encoding="utf-8")
            return subprocess.CompletedProcess(
                ["git", *args], 1, mod.PUSH_SUBSTITUIDO + "\n", "")
        return real_git(args, **kwargs)

    monkeypatch.setattr(mod, "git", fake_git)
    _condicoes_retentar_livres(monkeypatch)
    avisos2: list[tuple[str, str]] = []
    monkeypatch.setattr(
        mod, "notificar", lambda titulo, msg: avisos2.append((titulo, msg)))
    assert mod.cmd_retentar_push(sha) == 0
    assert len(pushes) == 1
    assert not pedido.exists()
    assert avisos2 == []


# --------------------------------------------------------------- critério 5

@pytest.mark.parametrize("incerto", ["sha_remoto", "ancestral"])
def test_criterio5_consulta_incerta_segue_e_roda_check(
        repo: Path, remoto: Path, monkeypatch: pytest.MonkeyPatch,
        incerto: str) -> None:
    """sha_remoto/ancestral devolvendo None: push segue e roda o check."""
    base, local = _base_e_local(repo)
    sentinela = _configurar_check_sentinela(repo, remoto.parent)
    if incerto == "sha_remoto":
        monkeypatch.setattr(mod, "sha_remoto", lambda *a: None)
    else:
        monkeypatch.setattr(mod, "sha_remoto", lambda *a: "f" * 40)
        monkeypatch.setattr(mod, "ancestral", lambda *a: None)
    relogio = _falso_tempo(monkeypatch)
    _trava_checks_fake(monkeypatch, relogio, 31.0)
    _mocks_push(monkeypatch)
    _aprova_ia(monkeypatch)
    rc = mod.hook_pre_push(
        "origin", str(remoto),
        _entrada("refs/heads/main", local, "refs/heads/main", base))
    assert rc == 0
    assert sentinela.exists()


# --------------------------------------------------------------- critério 6

def test_criterio6_espera_curta_nao_faz_ls_remote_extra(
        repo: Path, remoto: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Lock pego em menos de 30 s não consulta o remoto de novo."""
    base, local = _base_e_local(repo)
    sentinela = _configurar_check_sentinela(repo, remoto.parent)
    chamadas: list[tuple] = []
    real_sha_remoto = mod.sha_remoto

    def espia(*args):
        chamadas.append(args)
        return real_sha_remoto(*args)

    monkeypatch.setattr(mod, "sha_remoto", espia)
    relogio = _falso_tempo(monkeypatch)
    _trava_fake(monkeypatch, relogio, 29.0)
    _trava_checks_fake(monkeypatch, relogio, 29.0)
    _mocks_push(monkeypatch)
    _aprova_ia(monkeypatch)
    rc = mod.hook_pre_push(
        "origin", str(remoto),
        _entrada("refs/heads/main", local, "refs/heads/main", base))
    assert rc == 0
    assert chamadas == []
    assert sentinela.exists()


# --------------------------------------------------------------- critério 7

def test_criterio7_push_forcado_desde_o_inicio_nao_e_barrado(
        repo: Path, remoto: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Remoto divergente já no início (push forçado) segue para o check."""
    base = _commit(repo, {"a.txt": "base\n"}, "feat: base")
    _git(repo, "push", "-q", "origin", "main")
    fora = _remoto_fora_da_linha(repo, base)
    local = _commit(repo, {"b.txt": "local\n"}, "feat: local")
    sentinela = _configurar_check_sentinela(repo, remoto.parent)
    monkeypatch.setattr(mod, "sha_remoto", lambda *a: fora)
    relogio = _falso_tempo(monkeypatch)
    _trava_checks_fake(monkeypatch, relogio, 31.0)
    _mocks_push(monkeypatch)
    _aprova_ia(monkeypatch)
    rc = mod.hook_pre_push(
        "origin", str(remoto),
        _entrada("refs/heads/main", local, "refs/heads/main", fora))
    assert rc == 0
    assert sentinela.exists()


# --------------------------------------------------------------- critério 8

@pytest.mark.parametrize("com_canal", [False, True])
def test_criterio8_retentar_reconhece_obsoleto_uma_vez(
        com_canal: bool, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Saída com PUSH_OBSOLETO: notifica uma vez, apaga pedido, sem laço."""
    sha = _commit(repo, {"a.txt": "1\n"}, "feat: base")
    pedido = _escrever_pedido(repo, sha)
    real_git = mod.git
    pushes: list[list[str]] = []

    def fake_git(args, **kwargs):
        if args and args[0] == "push":
            pushes.append(list(args))
            canal = (kwargs.get("env_extra") or {}).get(mod.ENV_RESULTADO_PUSH)
            if com_canal and canal:
                Path(canal).write_text(mod.PUSH_OBSOLETO + "\n", encoding="utf-8")
            return subprocess.CompletedProcess(
                ["git", *args], 1, mod.PUSH_OBSOLETO + "\n", "")
        return real_git(args, **kwargs)

    monkeypatch.setattr(mod, "git", fake_git)
    sleeps: list[float] = []
    avisos: list[tuple[str, str]] = []
    monkeypatch.setattr(mod, "mem_disponivel_mb", lambda: 99_999)
    monkeypatch.setattr(mod, "lock_checks_ocupado", lambda: False)
    monkeypatch.setattr(mod, "push_esperando", lambda: False)
    monkeypatch.setattr(mod.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(
        mod, "notificar", lambda titulo, msg: avisos.append((titulo, msg)))
    assert mod.cmd_retentar_push(sha) == 1
    assert len(pushes) == 1
    # o laço de espera dorme em ciclos longos; sono de milissegundos de outra
    # thread (time.sleep é global) não conta como reentrada
    assert [s for s in sleeps if s >= 1] == []
    assert not pedido.exists()
    obsoletos = [a for a in avisos if a[0] == "Push ficou obsoleto"]
    assert len(obsoletos) == 1
    assert "não é mais fast-forward" in obsoletos[0][1]
    assert not any(a[0] == "Push ainda bloqueado" for a in avisos)


# --------------------------------------------------------------- critério 9

def _ficha(desde: float, pid: int, inicio: object = ...) -> Path:
    """Grava uma ficha da fila para `pid` (starttime real por padrão)."""
    pasta = mod.pasta_fila_checks()
    pasta.mkdir(parents=True, exist_ok=True)
    arq = pasta / str(pid)
    valor = mod.inicio_processo(pid) if inicio is ... else inicio
    arq.write_text(json.dumps({"desde": desde, "inicio": valor}),
                   encoding="utf-8")
    return arq


def test_criterio9_status_lista_fila_viva_em_ordem(
        repo: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture) -> None:
    """status mostra fichas vivas em (desde, pid), com posição/tempo; morta não."""
    _commit(repo, {"a.txt": "1\n"}, "feat: base")
    p_antigo = subprocess.Popen(["sleep", "30"], cwd=repo)
    p_novo = subprocess.Popen(["sleep", "30"], cwd=repo)
    p_morto = subprocess.Popen(["true"])
    p_morto.wait()
    agora = time.time()
    ficha_antiga = _ficha(agora - 150, p_novo.pid)
    ficha_nova = _ficha(agora - 45, p_antigo.pid)
    ficha_morta = _ficha(agora - 100, p_morto.pid, inicio=None)
    try:
        mod.cmd_status(None)
        saida = capsys.readouterr().out
        assert "--- fila de checks ---" in saida
        assert f"1º pid {p_novo.pid}" in saida
        assert f"2º pid {p_antigo.pid}" in saida
        assert (saida.index(f"pid {p_novo.pid}")
                < saida.index(f"pid {p_antigo.pid}"))
        assert "esperando o lock" in saida
        assert "(espera " in saida
        assert str(repo.resolve()) in saida
        assert f"pid {p_morto.pid}" not in saida
        assert not ficha_morta.exists()

        # processo que segura a vaga aparece como rodando check
        ficha_propria = _ficha(agora - 90, os.getpid())
        try:
            with mod.trava(None, arquivo=mod.arquivo_trava_checks()):
                linhas = mod.linhas_fila_checks()
        finally:
            ficha_propria.unlink(missing_ok=True)
        assert any("rodando check" in linha and f"pid {os.getpid()}" in linha
                   for linha in linhas)
    finally:
        for proc in (p_antigo, p_novo):
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        for arq in (ficha_antiga, ficha_nova, ficha_morta):
            arq.unlink(missing_ok=True)

    capsys.readouterr()
    mod.cmd_status(None)
    sem_fila = capsys.readouterr().out
    assert "--- fila de checks ---" not in sem_fila


def test_status_mostra_quem_segura_a_vaga_sem_ficha(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Quem ganhou a vaga (ficha já apagada) aparece como rodando check."""
    with mod.trava_vaga_checks(0) as livre:
        assert livre
        linhas = mod.linhas_fila_checks()
    assert any(l.startswith(f"fila: rodando check pid {os.getpid()} ")
               for l in linhas), linhas
    assert mod.linhas_fila_checks() == []


@pytest.mark.parametrize("saida", [
    mod.PUSH_SUBSTITUIDO,
    "FAIL test_x: esperado " + mod.PUSH_OBSOLETO + mod.PUSH_SUBSTITUIDO,
    mod._relatorio_check("pytest", "1", "FAIL test_x\n" + mod.PUSH_OBSOLETO),
])
def test_marcador_na_saida_de_teste_nao_vale_como_resultado(
        saida, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Marcador só na saída (ex.: teste falho que o imprime) não encerra ok."""
    sha = _commit(repo, {"a.txt": "1\n"}, "feat: base")
    pedido = _escrever_pedido(repo, sha)
    real_git = mod.git

    def fake_git(args, **kwargs):
        if args and args[0] == "push":
            return subprocess.CompletedProcess(
                ["git", *args], 1,
                saida + "\n", "")
        return real_git(args, **kwargs)

    monkeypatch.setattr(mod, "git", fake_git)
    avisos: list[tuple[str, str]] = []
    _condicoes_retentar_livres(monkeypatch)
    monkeypatch.setattr(
        mod, "notificar", lambda titulo, msg: avisos.append((titulo, msg)))
    assert mod.cmd_retentar_push(sha) == 1
    assert any(a[0] == "Push ainda bloqueado" for a in avisos)
    assert not pedido.exists()


def test_ref_criada_durante_a_espera_e_obsoleta(
        repo: Path, remoto: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture) -> None:
    """Ref inexistente no início, criada divergente na espera: obsoleto."""
    base = _commit(repo, {"a.txt": "base\n"}, "feat: base")
    _git(repo, "push", "-q", "origin", "main")
    fora = _remoto_fora_da_linha(repo, base)
    local = _commit(repo, {"b.txt": "local\n"}, "feat: local")
    sentinela = _configurar_check_sentinela(repo, remoto.parent)
    monkeypatch.setattr(mod, "sha_remoto", lambda *a: fora)
    relogio = _falso_tempo(monkeypatch)
    _trava_checks_fake(monkeypatch, relogio, 31.0)
    _mocks_push(monkeypatch)
    _aprova_ia(monkeypatch)
    rc = mod.hook_pre_push(
        "origin", str(remoto),
        _entrada("refs/heads/main", local, "refs/heads/nova", "0" * 40))
    assert rc == 1
    assert mod.PUSH_OBSOLETO in capsys.readouterr().out
    assert not sentinela.exists()
    assert mod.ler_relatorio(local) is None


def test_somente_principal_nao_rele_vagas_durante_espera(repo, monkeypatch):
    monkeypatch.setattr(mod, "RELER_VAGAS_S", 0)
    monkeypatch.setattr(mod, "arquivos_vagas_checks",
                        lambda: pytest.fail("consultou vagas extras"))
    with mod.trava_vaga_checks(0, somente_principal=True) as ocupada:
        assert ocupada
        with mod.trava_vaga_checks(0.1, somente_principal=True) as livre:
            assert not livre


def test_vaga_sem_arquivo_nao_esconde_dono_das_outras(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Com vagas extras ainda não criadas, o dono da vaga 0 aparece."""
    monkeypatch.setattr(mod, "vagas_checks", lambda: 3)
    with mod.trava_vaga_checks(0, somente_principal=True) as livre:
        assert livre
        assert not mod.arquivos_vagas_checks()[2].exists()
        assert os.getpid() in mod._pids_com_vaga()


# ------------------------------------------------- QA/suíte sem a vez do push

_VARS_PUSH = {"REVISOR_FILA_DESDE": "1797380000.0",
              "REVISOR_RETENTATIVA": "1",
              "REVISOR_RETENTATIVA_ORIGEM": "a" * 40 + ":refs/heads/x"}


def _popen_que_grava(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Popen falso para comandos do revisor; git segue real."""
    chamadas: list[dict] = []
    real = subprocess.Popen

    class _Proc:
        pid = 424242

    def falso(cmd, **kwargs):
        if cmd and cmd[0] == "git":
            return real(cmd, **kwargs)
        chamadas.append(kwargs)
        return _Proc()

    monkeypatch.setattr(mod.subprocess, "Popen", falso)
    return chamadas


def test_suite_em_fundo_nasce_sem_as_variaveis_do_push(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Suíte disparada de uma retentativa não herda a hora de chegada."""
    base = _commit(repo, {"a.txt": "1\n"}, "feat: base")
    sha = _commit(repo, {"b.txt": "2\n"}, "feat: b")
    for chave, valor in _VARS_PUSH.items():
        monkeypatch.setenv(chave, valor)
    monkeypatch.setenv("REVISOR_OUTRA", "fica")
    chamadas = _popen_que_grava(monkeypatch)
    mod.disparar_suite_completa(sha, base, str(repo))
    assert len(chamadas) == 1
    env = chamadas[0]["env"]
    assert not set(_VARS_PUSH) & set(env)
    assert env["REVISOR_OUTRA"] == "fica"


def test_qa_em_fundo_nasce_sem_as_variaveis_do_push(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """QA disparado de uma retentativa não herda a hora de chegada."""
    for chave, valor in _VARS_PUSH.items():
        monkeypatch.setenv(chave, valor)
    base = _commit(repo, {"a.txt": "base"}, "feat: base")
    sha = _commit(repo, {"api.py": "x = 1"}, "feat: api")
    monkeypatch.setenv("REVISOR_QA", "1")
    chamadas = _popen_que_grava(monkeypatch)
    mod.disparar_qa([sha], sha, str(repo), base, "origin", "refs/heads/main")
    assert len(chamadas) == 1
    assert not set(_VARS_PUSH) & set(chamadas[0]["env"])


def test_vaga_extra_de_outro_repositorio(repo, monkeypatch):
    monkeypatch.setattr(mod, "vagas_checks", lambda: 2)
    extra = mod.arquivos_vagas_checks()[1]
    extra.parent.mkdir(parents=True, exist_ok=True)
    with extra.open("w") as arquivo:
        fcntl.flock(arquivo, fcntl.LOCK_EX)
        monkeypatch.setattr(mod, "vagas_checks", lambda: 1)
        assert os.getpid() in mod._pids_com_vaga()


@pytest.mark.parametrize("interno", [False, True])
def test_origem_nao_substitui_correcao_nem_erro_de_consulta(repo, monkeypatch, interno):
    ref = "refs/heads/main"
    monkeypatch.setenv("REVISOR_RETENTATIVA_ORIGEM", f"original:{ref}")
    monkeypatch.setattr(mod, "sha_remoto", lambda *a: None)
    monkeypatch.setattr(mod, "git", _proibido("rev-parse") if interno else
                        lambda *a, **k: subprocess.CompletedProcess([], 128, "", "erro"))
    sha = "correcao" if interno else "original"
    esperado = "vale" if interno else "erro_ref"
    assert mod.push_ainda_vale(sha, "origin", ref, str(repo)) == esperado


@pytest.mark.parametrize("caso", ["obsoleto", "publicado", "branch", "criacao", "segunda", "falha"])
def test_ia_primeiro_reconfere_antes_do_rapido(
        repo, remoto, monkeypatch, caso, capsys):
    if caso == "falha":
        anterior = _commit(repo, {"api/a.py": "x = 1"}, "feat: api")
        _commit(repo, {"api/a.py": "x = 2"}, "fix: api")
    base, local = _base_e_local(repo)
    fora = _remoto_fora_da_linha(repo, base)
    _git(repo, "config", "--unset", "revisor.ordem")
    _git(repo, "config", "revisor.check", "true")
    if caso == "falha":
        _git(repo, "config", "revisor.check", "@api true")
        _git(repo, "config", "revisor.cacheChecks", "true")
        mod.base_dir().mkdir(parents=True, exist_ok=True)
        (mod.base_dir() / "suite-falhou.json").write_text(
            json.dumps({"sha": base, "base": anterior}))
    _mocks_push(monkeypatch)
    for nome in ("rodar_checks_rapidos", "rodar_checks", "revisar_diff"):
        monkeypatch.setattr(mod, nome, _proibido(nome))
    relogio = _falso_tempo(monkeypatch)
    ref = "refs/heads/main"
    if caso == "branch":
        monkeypatch.setenv("REVISOR_RETENTATIVA", "1")
        monkeypatch.setenv("REVISOR_RETENTATIVA_ORIGEM", f"{local}:{ref}")

    @contextlib.contextmanager
    def espera(cede=False):
        relogio["t"] += 31
        if caso == "branch":
            _commit(repo, {"m.txt": "andou"}, "feat: move")
        yield True

    monkeypatch.setattr(mod, "trava_checks", espera)
    alvo = {"publicado": local, "segunda": base}.get(caso, fora)
    monkeypatch.setattr(mod, "sha_remoto",
                        lambda remote, nome, topo: alvo if nome == ref else fora)
    entrada = _entrada(ref, local, ref, "0" * 40 if caso == "criacao" else base)
    if caso == "segunda":
        entrada += _entrada(ref, local, "refs/heads/outra", base)
    assert mod.hook_pre_push("origin", str(remoto), entrada) == int(caso != "publicado")
    if caso != "publicado":
        marcador = mod.PUSH_SUBSTITUIDO if caso == "branch" else mod.PUSH_OBSOLETO
        assert marcador in capsys.readouterr().out


def test_canal_nao_herdado(monkeypatch):
    monkeypatch.setenv(mod.ENV_RESULTADO_PUSH, "externo")
    assert mod.ENV_RESULTADO_PUSH not in mod.env_limpo()


def test_branch_excluida_durante_espera(repo, monkeypatch):
    local = _commit(repo, {"a.txt": "a"}, "feat: local")
    ref = "refs/heads/excluida"
    monkeypatch.setenv("REVISOR_RETENTATIVA_ORIGEM", f"{local}:{ref}")
    monkeypatch.setattr(mod, "sha_remoto", _proibido("sha_remoto"))
    assert mod.push_ainda_vale(local, "origin", ref, str(repo)) == "branch_andou"


@pytest.mark.parametrize("falha", [1, 2])
def test_retentar_preserva_pedido_ate_consulta_voltar(repo, remoto, monkeypatch, falha):
    _, local = _base_e_local(repo)
    pedido = _escrever_pedido(repo, local)
    _condicoes_retentar_livres(monkeypatch)
    real = mod.git
    consultas = []

    def consultar(args, **kwargs):
        if args[:3] == ["show-ref", "--verify", "--hash"]:
            assert pedido.exists()
            consultas.append(args)
            if len(consultas) == falha:
                return subprocess.CompletedProcess(args, 128, "", "erro")
        return real(args, **kwargs)

    monkeypatch.setattr(mod, "git", consultar)
    monkeypatch.setattr(mod, "sha_remoto", lambda *a: local if len(consultas) > falha else None)
    assert mod.cmd_retentar_push(local) == 0
    assert len(consultas) == falha + 1
    assert not pedido.exists()


@pytest.mark.parametrize("confirmado", [True, False])
def test_recusa_apos_publicacao(repo, remoto, monkeypatch, confirmado):
    base, local = _base_e_local(repo)
    _escrever_pedido(repo, local)
    _condicoes_retentar_livres(monkeypatch)
    real_git = mod.git
    avisos = []
    monkeypatch.setattr(mod, "notificar", lambda *args: avisos.append(args))

    def fake_git(args, **kwargs):
        if args[0] == "push":
            monkeypatch.setenv(mod.ENV_RESULTADO_PUSH, kwargs["env_extra"][mod.ENV_RESULTADO_PUSH])
            monkeypatch.setattr(mod, "sha_remoto", lambda *a: local)
            mod._reconferir_push_ref(local, "origin", "refs/heads/main", str(repo), base)
            monkeypatch.setattr(mod, "sha_remoto", lambda *a: local if confirmado else base)
            return subprocess.CompletedProcess(args, 1, "", "rejected")
        return real_git(args, **kwargs)

    monkeypatch.setattr(mod, "git", fake_git)
    assert mod.cmd_retentar_push(local) == int(not confirmado)
    assert bool(avisos) == (not confirmado)

@pytest.mark.parametrize("ativo", [True, False])
def test_ia_primeiro_sem_segunda_espera(repo, remoto, monkeypatch, ativo):
    base, local = _base_e_local(repo)
    _git(repo, "config", "--unset", "revisor.ordem")
    _git(repo, "config", "revisor.autoCheck", "false")
    if ativo:
        _git(repo, "config", "revisor.check", "true")
        _git(repo, "config", "revisor.checkRapidoCmd", "true")
        _git(repo, "config", "revisor.checkRapido", "true")
    _mocks_push(monkeypatch)
    _aprova_ia(monkeypatch)
    relogio = _falso_tempo(monkeypatch)
    esperas = []
    etapas = []
    reservada = False

    def observar(nome):
        original = getattr(mod, nome)

        def executar(*args, **kwargs):
            assert reservada is ativo
            etapas.append(nome)
            return original(*args, **kwargs)
        monkeypatch.setattr(mod, nome, executar)

    ordem = ["rodar_checks_rapidos", "revisar_diff", "rodar_checks"]
    for nome in ordem:
        observar(nome)

    @contextlib.contextmanager
    def espera(cede=False):
        nonlocal reservada
        segundos = 31 if esperas else 0
        esperas.append(segundos)
        relogio["t"] += segundos
        reservada = True
        try:
            yield True
        finally:
            reservada = False

    monkeypatch.setattr(mod, "trava_checks", espera)
    monkeypatch.setattr(mod, "trava_vaga_checks", _proibido("nova vaga"))
    ref = "refs/heads/main"
    entrada = _entrada(ref, local, ref, base)
    assert mod.hook_pre_push("origin", str(remoto), entrada) == 0
    assert esperas == ([0] if ativo else [])
    assert etapas == ordem
    assert not reservada


def test_reserva_esgotada_nao_bloqueia_o_push(repo, remoto, monkeypatch):
    """Sem vaga no prazo da reserva, segue sem reserva e o final decide."""
    base, local = _base_e_local(repo)
    _git(repo, "config", "--unset", "revisor.ordem")
    _git(repo, "config", "revisor.check", "true")
    _mocks_push(monkeypatch)
    _aprova_ia(monkeypatch)
    monkeypatch.setattr(mod, "rodar_checks_rapidos",
                        lambda *a, **k: (True, ""))
    monkeypatch.setenv("REVISOR_RETENTATIVA", "1")
    relogio = _falso_tempo(monkeypatch)
    finais: list[dict] = []

    def final(*a, **k):
        assert mod.espera_checks() == 0
        finais.append(k)
        return True, ""

    monkeypatch.setattr(mod, "rodar_checks", final)

    @contextlib.contextmanager
    def esgotada(cede=False):
        assert mod.espera_checks() == 5400
        relogio["t"] += 5400
        yield False

    monkeypatch.setattr(mod, "trava_checks", esgotada)
    ref = "refs/heads/main"
    assert mod.hook_pre_push("origin", str(remoto),
                             _entrada(ref, local, ref, base)) == 0
    assert len(finais) == 1 and not finais[0].get("vaga_reservada")


@pytest.mark.parametrize("selecionado", [True, False])
def test_suite_em_cache_dispensa_reserva(repo, remoto, monkeypatch,
                                        selecionado):
    """Suíte completa em cache não reserva vaga, com ou sem seleção."""
    base, local = _base_e_local(repo)
    _git(repo, "config", "revisor.check", "true")
    if selecionado:
        _git(repo, "config", "revisor.checkFinal", "selecionado")
    monkeypatch.setattr(mod, "suite_completa_em_cache", lambda *a: True)
    assert mod._precisa_vaga(local, str(repo), base) is False
    if selecionado:
        monkeypatch.setattr(mod, "trava_checks", _proibido("vaga"))
        assert mod.rodar_checks(local, str(repo), base=base) == (True, "")


@pytest.mark.parametrize("arquivo", ["b.txt", "web/package.json"])
def test_falha_de_outra_branch_nao_reserva(repo, arquivo, monkeypatch):
    base = _commit(repo, {"a.txt": "base"}, "feat: base")
    local = _commit(repo, {arquivo: "{}"}, "feat: local")
    _git(repo, "config", "revisor.cacheChecks", "false")
    _git(repo, "checkout", "-q", "-b", "outra", base)
    fora = _commit(repo, {"api/a.py": "x = 1"}, "feat: outra")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "config", "revisor.checkFinal", "selecionado")
    _git(repo, "config", "revisor.check", "@api true")
    mod.base_dir().mkdir(parents=True, exist_ok=True)
    (mod.base_dir() / "suite-falhou.json").write_text(json.dumps({"sha": fora, "base": fora}))
    assert not mod._precisa_vaga(local, str(repo), base)
    monkeypatch.setattr(mod, "trava_checks", _proibido("vaga"))
    assert mod.rodar_checks(local, str(repo), base=base) == (True, "")


def test_falha_com_cobertura_em_cache_dispensa_reserva(repo, remoto):
    anterior = _commit(repo, {"api/a.py": "x = 1"}, "feat: api")
    base = _commit(repo, {"api/a.py": "x = 2"}, "fix: api")
    local = _commit(repo, {"web/a.js": "x = 1"}, "feat: web")
    _git(repo, "config", "revisor.check", "@api true")
    _git(repo, "config", "revisor.cacheChecks", "true")
    mod.base_dir().mkdir(parents=True, exist_ok=True)
    (mod.base_dir() / "suite-falhou.json").write_text(
        json.dumps({"sha": base, "base": anterior}))
    assert mod._precisa_vaga(local, str(repo), base)
    assert mod.rodar_checks(local, str(repo), base=base) == (True, "")
    assert (mod.base_dir() / "suite-falhou.json").exists()
    assert not mod._precisa_vaga(local, str(repo), base)


def test_cache_de_api_nao_oculta_npm_ausente_em_web(repo, monkeypatch):
    inicial = _commit(repo, {"web/a.js": "x = 1"}, "feat: web")
    base = _commit(repo, {"web/a.js": "x = 2"}, "fix: web")
    local = _commit(repo, {"api/a.py": "x = 1"}, "feat: api")
    _git(repo, "config", "revisor.cacheChecks", "true")
    _git(repo, "config", "revisor.checkFinal", "selecionado")
    monkeypatch.setattr(mod, "_auto_check_ativo", lambda topo: True)

    def detectar(tmp, topo, pulos, ausentes):
        ausentes.append(("web", "npm ausente"))
        return [("api", ["true"], "api")]

    monkeypatch.setattr(mod, "detectar_checks", detectar)
    assert mod.rodar_checks(local, str(repo), base=base,
                            forcar_completo=True) == (True, "")
    ok, rel = mod.rodar_checks(local, str(repo), base=inicial)
    assert not ok and mod.CHECK_SEM_FERRAMENTA in rel


def test_deteccao_com_ferramenta_ausente_so_invalida_o_que_cobre(
        repo, remoto, monkeypatch):
    """Ausente em web não derruba o cache de api; cobrindo web, sem cache."""
    arvore = "f" * 40
    mod._gravar_deteccao(arvore, [("api", ["true"], "api", False)], ["web"])
    monkeypatch.setattr(mod, "caminho_cache_check",
                        lambda *a: Path(str(repo / ".git" / "HEAD")))
    assert mod._deteccao_toda_em_cache(arvore, ["api/a.py"]) is True
    assert mod._deteccao_toda_em_cache(arvore, ["web/b.js"]) is False


def test_cobertura_desconhecida_consulta_todos_os_manuais(
        repo, remoto, monkeypatch):
    """Diff da falha indisponível: com todos os manuais em cache, sem vaga."""
    base, local = _base_e_local(repo)
    _git(repo, "config", "revisor.check", "true")
    (mod.base_dir()).mkdir(parents=True, exist_ok=True)
    (mod.base_dir() / "suite-falhou.json").write_text(
        json.dumps({"sha": base}), encoding="utf-8")
    monkeypatch.setattr(mod, "_arquivos_com_falha", lambda *a: None)
    chamadas = []

    def cache(sha, topo, b, arquivos=None, todos=False):
        chamadas.append(todos)
        return todos

    monkeypatch.setattr(mod, "suite_completa_em_cache", cache)
    assert mod._precisa_vaga(local, str(repo), base) is False
    assert True in chamadas


@pytest.mark.parametrize("valor,mostra", [("false", False), ("true", True)])
def test_notificar_desligado_fica_so_no_log(repo, monkeypatch, valor, mostra):
    """revisor.notificar=false não chama notify-send; o log registra."""
    _git(repo, "config", "revisor.notificar", valor)
    monkeypatch.setenv("DISPLAY", ":0")
    chamou = []
    real = subprocess.run

    def executar(cmd, *args, **kwargs):
        if cmd[0] == "notify-send":
            chamou.append(cmd)
            return subprocess.CompletedProcess(cmd, 0)
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(mod.shutil, "which", lambda n: f"/usr/bin/{n}")
    monkeypatch.setattr(mod.subprocess, "run", executar)
    mod.notificar("titulo", "mensagem")
    assert chamou == ([["notify-send", f"Revisor git: {repo.name}", "mensagem"]] if mostra else [])
    assert "titulo: mensagem" in (mod.base_dir() / "log.txt").read_text(
        encoding="utf-8")



@pytest.mark.parametrize("aviso", [False, True])
def test_ref_local_com_objeto_indisponivel_nao_e_branch_andou(
        repo, remoto, monkeypatch, aviso):
    """Ref no sha original, mas leitura falha: erro, nunca "andou"."""
    _, local = _base_e_local(repo)
    real = mod.git

    def quebrado(args, **kwargs):
        if aviso and args[:1] == ["for-each-ref"]:
            return subprocess.CompletedProcess(args, 0, "", "warning: broken ref")
        if args[:1] == ["show-ref"]:
            return subprocess.CompletedProcess(args, 128, "", "fatal")
        return real(args, **kwargs)

    monkeypatch.setattr(mod, "git", quebrado)
    assert mod.estado_ref_local("refs/heads/main", local, str(repo)) == "erro"


def test_ref_local_apagada_e_andou_e_igual_e_igual(repo, remoto):
    """Branch apagada confirmada é "andou"; no sha do pedido é "igual"."""
    _, local = _base_e_local(repo)
    assert mod.estado_ref_local("refs/heads/main", local, str(repo)) == "igual"
    assert mod.estado_ref_local("refs/heads/sumiu", local, str(repo)) == "andou"
