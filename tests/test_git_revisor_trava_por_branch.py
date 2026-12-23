"""Testes da trava por branch (`revisor.travaPorBranch`) e gravação atômica.

Segue o estilo de `tests/test_git_revisor_r18.py`: importa o módulo como
`mod`, usa o git real na fixture `repo` e helper `_commit`.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import threading
import time
from contextlib import nullcontext
from pathlib import Path

import pytest

_ARQUIVO = Path(__file__).parent.parent / "git_revisor.py"
_spec = importlib.util.spec_from_file_location("git_revisor", _ARQUIVO)
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _git(cwd: Path, *args: str):
    """Roda git no repositório de teste e devolve o processo."""
    import subprocess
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
    """Repositório git temporário isolado (config global e estado em tmp)."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global-config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("REVISOR_TRAVA_SEGURA", "REVISOR_RETENTATIVA",
                "REVISOR_RETENTATIVA_ORIGEM", "REVISOR_FILA_DESDE",
                "REVISOR_SEM_CORRECAO", "REVISOR_PULAR",
                mod.ENV_RESULTADO_PUSH):
        monkeypatch.delenv(var, raising=False)
    caminho = tmp_path / "repo"
    caminho.mkdir()
    _git(caminho, "init", "-q", "-b", "main")
    _git(caminho, "config", "user.email", "teste@exemplo.invalid")
    _git(caminho, "config", "user.name", "Teste")
    _git(caminho, "config", "revisor.enabled", "false")
    monkeypatch.chdir(caminho)
    return caminho


def _ligar_trava_por_branch(repo: Path) -> None:
    _git(repo, "config", "revisor.travaPorBranch", "true")


def _pedido_corrigir_push(repo: Path, sha: str) -> Path:
    """Grava o pedido de correção em segundo plano para `sha`."""
    pasta = mod.base_dir() / "push-fundo"
    pasta.mkdir(parents=True, exist_ok=True)
    caminho = pasta / f"{sha}.json"
    caminho.write_text(json.dumps({
        "pid": os.getpid(), "novos": [sha], "remote": "origin",
        "remote_ref": "refs/heads/main", "local_ref": "refs/heads/main",
        "relatorio": "relatorio",
    }), encoding="utf-8")
    return caminho


def test_branches_diferentes_seguram_juntas_e_mesma_em_fila(
        repo: Path) -> None:
    """Com a chave ligada, branches diferentes convivem; a mesma não."""
    _ligar_trava_por_branch(repo)
    ref = "refs/heads/main"
    assert mod.arquivo_trava_branch(ref) == (
        mod.base_dir() / "travas" /
        f"{hashlib.sha1(ref.encode('utf-8')).hexdigest()[:16]}.lock")
    with mod.trava_revisao(0, ref) as primeira:
        with mod.trava_revisao(0, "refs/heads/outra") as segunda:
            assert (primeira, segunda) == (True, True)
    with mod.trava_revisao(0, ref) as primeira:
        with mod.trava_revisao(0, ref) as segunda:
            assert (primeira, segunda) == (True, False)


def test_chave_desligada_refs_diferentes_disputam_a_trava_unica(
        repo: Path) -> None:
    """Sem a chave, comportamento antigo: LOCK_EX em base_dir()/lock."""
    with mod.trava_revisao(0, "refs/heads/main") as primeira:
        assert primeira is True
        with mod.trava_revisao(0, "refs/heads/outra") as segunda:
            assert segunda is False
        with mod.trava(0, arquivo=mod.base_dir() / "lock") as direta:
            assert direta is False


def test_convivencia_trava_do_repositorio_e_por_branch(repo: Path) -> None:
    """Trava do repositório (EX) e trava por branch (SH) se excluem."""
    _ligar_trava_por_branch(repo)
    ref = "refs/heads/main"
    with mod.trava(0) as ok:
        assert ok is True
        with mod.trava_revisao(0, ref) as por_branch:
            assert por_branch is False
    with mod.trava_revisao(0, ref) as por_branch:
        assert por_branch is True
        with mod.trava(0) as ok:
            assert ok is False
    # a trava da branch negada acima não ficou presa
    with mod.trava_revisao(0, ref) as por_branch:
        assert por_branch is True


def test_timeout_positivo_na_mesma_branch_devolve_false(
        repo: Path) -> None:
    """Espera curta (>0) pela mesma branch esgota e devolve False."""
    _ligar_trava_por_branch(repo)
    ref = "refs/heads/main"
    with mod.trava_revisao(0, ref) as primeira:
        assert primeira is True
        inicio = time.monotonic()
        with mod.trava_revisao(0.3, ref) as segunda:
            assert segunda is False
        assert time.monotonic() - inicio >= 0.2


def test_lock_ocupado_por_branch(repo: Path) -> None:
    """lock_ocupado(ref): livre, mesma branch presa, outra livre, repo preso."""
    _ligar_trava_por_branch(repo)
    ref = "refs/heads/main"
    outra = "refs/heads/outra"
    assert mod.lock_ocupado(ref) is False
    with mod.trava_revisao(0, ref) as ok:
        assert ok is True
        assert mod.lock_ocupado(ref) is True
        assert mod.lock_ocupado(outra) is False
    assert mod.lock_ocupado(ref) is False
    with mod.trava(0) as ok:
        assert ok is True
        assert mod.lock_ocupado(ref) is True


def test_lock_ocupado_sem_chave_ou_sem_ref(repo: Path) -> None:
    """Sem `ref` ou sem a chave ligada, sonda a trava do repositório como antes."""
    with mod.trava(0) as ok:
        assert ok is True
        assert mod.lock_ocupado() is True
        assert mod.lock_ocupado("refs/heads/main") is True
    assert mod.lock_ocupado() is False


def test_ref_da_trava(repo: Path) -> None:
    """local_ref de branch vence; ancestral vira branch atual; resto commit:."""
    base = _commit(repo, {"a.txt": "base\n"}, "base")
    assert (mod.ref_da_trava(
        [(base, "refs/heads/feature")], str(repo)) == "refs/heads/feature")
    assert mod.ref_da_trava([(base, None)], str(repo)) == "refs/heads/main"
    _git(repo, "checkout", "-q", "-b", "lado")
    lado = _commit(repo, {"lado.txt": "lado\n"}, "lado")
    _git(repo, "checkout", "-q", "main")
    assert (mod.ref_da_trava([(lado, None)], str(repo))
            == f"commit:{lado}")
    assert mod.ref_da_trava(
        [(base, "refs/heads/main"), (base, "refs/heads/outra")],
        str(repo)) is None
    assert mod.ref_da_trava(
        [(base, "refs/heads/main"), (base, "HEAD")], str(repo)) is None
    assert mod.ref_da_trava([], str(repo)) is None


def test_cmd_corrigir_push_outra_branch_presa_roda_com_espera_maior(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Outra branch presa não bloqueia; espera_checks vira 90 min no fluxo."""
    _ligar_trava_por_branch(repo)
    sha = _commit(repo, {"a.txt": "a\n"}, "base")
    _pedido_corrigir_push(repo, sha)
    vistas: list[float] = []

    def fluxo(*args: object, **kwargs: object) -> int:
        vistas.append(mod.espera_checks())
        return 0

    monkeypatch.setattr(mod, "fluxo_correcao", fluxo)
    monkeypatch.setattr(mod, "notificar", lambda *a, **k: None)
    with mod.trava_revisao(None, "refs/heads/outra") as outra:
        assert outra is True
        assert mod.cmd_corrigir_push(sha) == 0
    assert vistas == [90 * 60]


def test_cmd_corrigir_push_chave_desligada_e_trava_presa_nao_chama_fluxo(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sem a chave, trava do repositório presa bloqueia e não corre."""
    _git(repo, "config", "revisor.corrigirEsperaLockMin", "0.001")
    sha = _commit(repo, {"a.txt": "a\n"}, "base")
    _pedido_corrigir_push(repo, sha)
    chamadas: list[object] = []
    monkeypatch.setattr(mod, "fluxo_correcao",
                        lambda *a, **k: chamadas.append((a, k)) or 0)
    monkeypatch.setattr(mod, "notificar", lambda *a, **k: None)
    with mod.trava(None) as presa:
        assert presa is True
        assert mod.cmd_corrigir_push(sha) == 1
    assert chamadas == []


def test_esperar_fila_e_revisar_outra_branch_presa_nao_espera(
        repo: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture) -> None:
    """Outra branch presa não segura o push: revisar_refs roda direto."""
    _ligar_trava_por_branch(repo)
    sha = _commit(repo, {"a.txt": "a\n"}, "base")
    chamadas: list[object] = []
    monkeypatch.setattr(
        mod, "revisar_refs",
        lambda refs, remote: chamadas.append((refs, remote)) or 0)
    refs = [(sha, mod.VAZIO_SHA, "refs/heads/main", "refs/heads/main")]
    with mod.trava_revisao(None, "refs/heads/outra") as outra:
        assert outra is True
        assert mod.esperar_fila_e_revisar(refs, "origin") == 0
    assert chamadas == [(refs, "origin")]
    assert "aguardando revisão em andamento" not in capsys.readouterr().out


@pytest.mark.parametrize("antes,depois", [(True, True), (True, False), (False, True)])
def test_push_reagenda_sem_revisar_quando_trava_presa(
        repo: Path, monkeypatch: pytest.MonkeyPatch, antes: bool, depois: bool) -> None:
    if antes:
        _ligar_trava_por_branch(repo)
    sha = _commit(repo, {"a.txt": "a\n"}, "base")
    pedidos = []
    monkeypatch.setattr(mod, "TEMPO_ESPERA_PUSH", 0.3)
    monkeypatch.setattr(mod, "revisar_refs", lambda *_: pytest.fail("sem trava"))
    monkeypatch.setattr(mod, "disparar_retentar_push",
                        lambda *args: pedidos.append(args) or True)
    ref = "refs/heads/main"
    with mod.trava_revisao(None, ref) as presa:
        assert presa
        _git(repo, "config", "revisor.travaPorBranch", str(depois).lower())
        refs = [(sha, mod.VAZIO_SHA, ref, ref)]
        assert mod.esperar_fila_e_revisar(refs, "origin") == 1
    assert pedidos == [(sha, "origin", ref, ref, str(repo))]


@pytest.mark.parametrize("falha", ["open", "flock"])
def test_chave_desligada_reagenda_se_sondagem_falha(
        repo: Path, monkeypatch: pytest.MonkeyPatch, falha: str) -> None:
    sha = _commit(repo, {"a.txt": "a\n"}, "base")
    ref = "refs/heads/main"
    pedidos = []
    monkeypatch.setattr(mod, "lock_ocupado", lambda: True)
    monkeypatch.setattr(mod, "trava_revisao", lambda *_: nullcontext(False))
    monkeypatch.setattr(mod, "revisar_refs", lambda *_: pytest.fail("sem trava"))
    monkeypatch.setattr(mod, "disparar_retentar_push",
                        lambda *args: pedidos.append(args) or True)
    alvo = mod.arquivo_trava_branch(ref)
    original = mod._trava_presa

    def falhar(*args):
        raise OSError("falha na sondagem")

    def sondar(caminho, modo):
        assert caminho == alvo
        with monkeypatch.context() as patch:
            patch.setattr(Path if falha == "open" else mod.fcntl, falha, falhar)
            return original(caminho, modo)

    monkeypatch.setattr(mod, "_trava_presa", sondar)
    refs = [(sha, mod.VAZIO_SHA, ref, ref)]
    assert mod.esperar_fila_e_revisar(refs, "origin") == 1
    assert pedidos == [(sha, "origin", ref, ref, str(repo))]


def test_chave_desligada_outra_branch_presa_revisa_sem_lock(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Chave desligada: revisão de outra branch no modo novo não reagenda."""
    sha = _commit(repo, {"a.txt": "a\n"}, "base")
    chamadas: list[object] = []
    monkeypatch.setattr(mod, "TEMPO_ESPERA_PUSH", 0.3)
    monkeypatch.setattr(mod, "revisar_refs",
                        lambda refs, _remote: chamadas.append(refs) or 0)
    monkeypatch.setattr(mod, "disparar_retentar_push",
                        lambda *_: pytest.fail("reagendou"))
    _ligar_trava_por_branch(repo)
    ref = "refs/heads/main"
    with mod.trava_revisao(0, "refs/heads/outra") as presa:
        assert presa is True
        _git(repo, "config", "revisor.travaPorBranch", "false")
        refs = [(sha, mod.VAZIO_SHA, ref, ref)]
        assert mod.esperar_fila_e_revisar(refs, "origin") == 0
    assert chamadas == [refs]


def test_cmd_revisar_com_chave_nao_revisa_inconclusivo_de_outra_branch(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Inconclusivo de outra branch é pulado sem contar em cmd_revisar."""
    _ligar_trava_por_branch(repo)
    _commit(repo, {"base.txt": "base\n"}, "base")
    _git(repo, "checkout", "-q", "-b", "outra")
    outra = _commit(repo, {"outra.txt": "outra\n"}, "outra")
    _git(repo, "checkout", "-q", "main")
    sha = _commit(repo, {"main.txt": "main\n"}, "main")
    mod.marcar_inconclusivo(outra, "inconclusivo antigo")
    chamadas: list[str] = []
    monkeypatch.setattr(mod, "revisar_com_trava_ou_lote", lambda _sha: 0)
    monkeypatch.setattr(
        mod, "revisar_com_trava",
        lambda s, *a, **k: chamadas.append(s) or 0)
    assert mod.cmd_revisar(sha) == 0
    assert chamadas == []
    assert mod.esta_inconclusivo(outra) is True


def test_gravar_atomico_replace_falhando_nao_deixa_temporario(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """os.replace falhando mantém o conteúdo antigo e apaga o temporário."""
    base = mod.base_dir()
    base.mkdir(parents=True, exist_ok=True)
    destino = base / "suite-falhou.json"
    destino.write_text("antigo\n", encoding="utf-8")
    antes = set(base.iterdir())
    real_replace = mod.os.replace

    def replace_falha(*_args: object, **_kwargs: object) -> None:
        raise OSError("falha simulada no replace")

    monkeypatch.setattr(mod.os, "replace", replace_falha)
    with pytest.raises(OSError):
        mod._gravar_atomico(destino, "novo\n")
    assert destino.read_text(encoding="utf-8") == "antigo\n"
    assert list(base.glob(".tmp-*")) == []
    assert set(base.iterdir()) == antes
    # caminho feliz substitui o conteúdo e também não deixa temporário
    monkeypatch.setattr(mod.os, "replace", real_replace)
    mod._gravar_atomico(destino, "novo\n")
    assert destino.read_text(encoding="utf-8") == "novo\n"
    assert list(base.glob(".tmp-*")) == []


def test_apagar_suite_falhou_nao_apaga_registro_de_outro_sha(repo: Path) -> None:
    """_apagar_suite_falhou(sha) só apaga o registro daquele sha."""
    caminho = mod.base_dir() / "suite-falhou.json"
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(json.dumps({
        "sha": "a" * 40, "base": "b" * 40, "relatorio": "falhou",
    }), encoding="utf-8")
    mod._apagar_suite_falhou("b" * 40)
    assert caminho.exists()
    mod._apagar_suite_falhou("a" * 40)
    assert not caminho.exists()
    # com None (registro inválido) apaga como antes
    caminho.write_text("{quebrado", encoding="utf-8")
    mod._apagar_suite_falhou(None)
    assert not caminho.exists()


def test_espera_restante_vale_para_a_trava_do_repositorio(repo: Path) -> None:
    """Branch livre e repositório preso por instantes: espera e consegue."""
    _ligar_trava_por_branch(repo)
    presa = mod.trava(0)
    assert presa.__enter__() is True
    solta = threading.Timer(0.3, presa.__exit__, (None, None, None))
    solta.start()
    try:
        with mod.trava_revisao(10, "refs/heads/main") as ok:
            assert ok is True
    finally:
        solta.join()


def test_gravacao_espera_entre_leitura_e_remocao_da_falha(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod._gravar_suite_falhou("a", "", "antiga")
    caminho = mod.base_dir() / "suite-falhou.json"
    ler = mod._ler_json
    gravou = threading.Event()

    def gravar():
        mod._gravar_suite_falhou("b", "", "nova")
        gravou.set()

    escritor = threading.Thread(target=gravar)

    def ler_e_intercalar(arquivo):
        dados = ler(arquivo)
        if arquivo == caminho:
            escritor.start()
            assert not gravou.wait(0.2)
        return dados

    monkeypatch.setattr(mod, "_ler_json", ler_e_intercalar)
    mod._apagar_suite_falhou("a")
    escritor.join(timeout=5)
    assert gravou.is_set()
    assert ler(caminho)["sha"] == "b"


def test_suite_verde_nao_apaga_falha_gravada_por_outra_branch(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Falha que outra branch grava durante a suíte completa sobrevive."""
    sha = _commit(repo, {"a.py": "a = 1\n"}, "base")
    _git(repo, "config", "revisor.checkFinal", "selecionado")
    mod._gravar_suite_falhou("a" * 40, "", "falha antiga")
    monkeypatch.setattr(mod, "_falha_ancestral",
                        lambda *a, **k: ("a" * 40, True))

    def completos(*_args: object, **_kwargs: object) -> tuple[bool, str]:
        mod._gravar_suite_falhou("b" * 40, "", "falha de outra branch")
        return True, ""

    monkeypatch.setattr(mod, "_rodar_checks_completos", completos)
    assert mod.rodar_checks(sha, str(repo)) == (True, "")
    restou = mod._ler_json(mod.base_dir() / "suite-falhou.json")
    assert restou is not None and restou["sha"] == "b" * 40


def test_cmd_corrigir_com_chave_nao_espera_outra_branch(
        repo: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture) -> None:
    """`corrigir` segura só a trava da própria branch."""
    _ligar_trava_por_branch(repo)
    sha = _commit(repo, {"a.txt": "a\n"}, "base")
    monkeypatch.setattr(mod, "esta_aprovado", lambda _sha: True)
    with mod.trava_revisao(0, "refs/heads/outra") as outra:
        assert outra is True
        assert mod.cmd_corrigir(sha) == 0
    assert "já está aprovado" in capsys.readouterr().out
