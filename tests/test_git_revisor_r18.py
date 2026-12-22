"""Testes da aprovação reaproveitada após rebase limpo (aprovação por patch).

Segue o estilo de `tests/test_git_revisor_r5b.py` (importar o módulo como
`mod`, fixture `repo` com git real e helper `_commit`).
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

_ARQUIVO = Path(__file__).parent.parent / "git_revisor.py"
_spec = importlib.util.spec_from_file_location("git_revisor", _ARQUIVO)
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


def _sha(repo: Path, ref: str = "HEAD") -> str:
    """Sha completo da ref dada."""
    return _git(repo, "rev-parse", ref).stdout.strip()


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Repositório git temporário com o revisor desligado, como cwd."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global-config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    caminho = tmp_path / "repo"
    caminho.mkdir()
    _git(caminho, "init", "-q", "-b", "main")
    _git(caminho, "config", "user.email", "teste@exemplo.invalid")
    _git(caminho, "config", "user.name", "Teste")
    _git(caminho, "config", "revisor.enabled", "false")
    monkeypatch.chdir(caminho)
    return caminho


def _cenario_rebase(repo: Path) -> tuple[str, str, str, str]:
    """Base A; X sobre A; Z sobre A; X' = X em cima de Z. Devolve (A, X, Z, X')."""
    base = _commit(repo, {"a.txt": "base\n"}, "base A")
    original = _commit(repo, {"x.txt": "conteudo x\n"}, "feat: x")
    _git(repo, "reset", "-q", "--hard", base)
    _commit(repo, {"z.txt": "conteudo z\n"}, "feat: z")
    _git(repo, "cherry-pick", original)
    return base, original, _sha(repo, "HEAD~1"), _sha(repo, "HEAD")


def _proibido(nome: str):
    """Função que falha o teste se chamada."""
    def _chamada(*_args: object, **_kwargs: object):
        raise AssertionError(f"{nome} não deveria ser chamado")
    return _chamada


def test_impressao_igual_apos_rebase_limpo(repo: Path) -> None:
    """Mesmo conteúdo em base nova: sha difere, impressão igual, patch-id vem."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    assert original != rebaseado
    imp_original = mod.impressao_commit(original)
    imp_rebaseado = mod.impressao_commit(rebaseado)
    assert imp_original is not None and imp_rebaseado is not None
    assert imp_original[0] == imp_rebaseado[0]
    assert imp_original[1] and imp_rebaseado[1]


def test_impressao_muda_quando_conteudo_muda(repo: Path) -> None:
    """Linha alterada (conflito resolvido à mão) muda a impressão."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    imp_antes = mod.impressao_commit(rebaseado)
    assert imp_antes is not None
    (repo / "x.txt").write_text("conteudo x\nlinha extra do conflito\n",
                                encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--amend", "--no-edit")
    alterado = _sha(repo)
    assert alterado != rebaseado
    imp_depois = mod.impressao_commit(alterado)
    assert imp_depois is not None
    assert imp_depois[0] != imp_antes[0]
    assert mod.impressao_commit(original) is not None


def test_impressao_muda_com_diferenca_so_de_espacos(repo: Path) -> None:
    """Só indentação muda a impressão (mais estrita que `git patch-id`)."""
    _commit(repo, {"a.txt": "base\n"}, "base A")
    com_dois = _commit(repo, {"x.txt": "linha\n  indentada\n"}, "feat: x")
    _git(repo, "reset", "-q", "--hard", "HEAD~1")
    com_quatro = _commit(repo, {"x.txt": "linha\n    indentada\n"}, "feat: x")
    imp_dois = mod.impressao_commit(com_dois)
    imp_quatro = mod.impressao_commit(com_quatro)
    assert imp_dois is not None and imp_quatro is not None
    assert imp_dois[0] != imp_quatro[0]


def test_impressao_muda_quando_so_mensagem_muda(repo: Path) -> None:
    """Mesmo diff com mensagem nova (amend) muda a impressão."""
    _commit(repo, {"base.txt": "base\n"}, "chore: base")  # raiz não tem impressão
    sha =_commit(repo, {"x.txt": "conteudo\n"}, "feat: x")
    imp_antes = mod.impressao_commit(sha)
    assert imp_antes is not None
    _git(repo, "commit", "-q", "--amend", "-m", "feat: x com outro texto")
    novo = _sha(repo)
    assert novo != sha
    imp_depois = mod.impressao_commit(novo)
    assert imp_depois is not None
    assert imp_depois[0] != imp_antes[0]


def test_impressao_merge_e_raiz_devolvem_none(repo: Path) -> None:
    """Merge (vários pais) e commit raiz (sem pai) não têm impressão."""
    raiz = _commit(repo, {"a.txt": "base\n"}, "base A")
    assert mod.impressao_commit(raiz) is None
    _git(repo, "checkout", "-q", "-b", "ramo")
    _commit(repo, {"b.txt": "ramo\n"}, "feat: ramo")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, {"c.txt": "main\n"}, "feat: main")
    _git(repo, "merge", "-q", "--no-ff", "ramo", "-m", "merge ramo")
    assert mod.impressao_commit(_sha(repo)) is None


def test_marcar_aprovado_grava_patch_e_herda(repo: Path) -> None:
    """Aprovação codex grava a impressão; X' herda, X não, glm/nada não grava."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    mod.marcar_aprovado(original, "ok", familia="codex")
    impressao = mod.impressao_commit(original)
    assert impressao is not None
    pasta = mod.base_dir() / "aprovados-patch"
    assert (pasta / impressao[0]).exists()
    herdado = mod.aprovacao_herdavel(rebaseado)
    assert herdado is not None and herdado["sha"] == original
    assert mod.aprovacao_herdavel(original) is None  # mesmo sha não herda
    antes = set(pasta.iterdir())
    outro1 = _commit(repo, {"o1.txt": "1\n"}, "feat: o1")
    mod.marcar_aprovado(outro1, "ok", familia="glm")
    outro2 = _commit(repo, {"o2.txt": "2\n"}, "feat: o2")
    mod.marcar_aprovado(outro2, "ok", familia=None)
    assert set(pasta.iterdir()) == antes


def test_condicional_herda_so_com_o_conserto_no_push(repo: Path) -> None:
    """Lote consertado (R requer F) rebaseado: R' herda só se F' vai junto."""
    base = _commit(repo, {"a.txt": "base\n"}, "base A")
    ruim = _commit(repo, {"r.txt": "ruim\n"}, "feat: r")
    conserto = _commit(repo, {"f.txt": "conserto\n"}, "fix: ajustes de r")
    mod.marcar_aprovado(conserto, "ok", familia="codex")
    mod.marcar_aprovado(ruim, "ok", familia="codex", requer=conserto)
    _git(repo, "reset", "-q", "--hard", base)
    _commit(repo, {"z.txt": "conteudo z\n"}, "feat: z")
    _git(repo, "cherry-pick", ruim, conserto)
    ruim2, conserto2 = _sha(repo, "HEAD~1"), _sha(repo, "HEAD")
    assert mod.prefixo_herdado([ruim2], str(repo)) == []  # sem o conserto
    herdados = mod.prefixo_herdado([ruim2, conserto2], str(repo))
    assert [sha for sha, _d in herdados] == [ruim2, conserto2]
    assert herdados[0][1]["requer"] == conserto2  # aponta para o sha novo
    mod.registrar_herdados(herdados)
    assert mod.aprovado_para(ruim2, conserto2)
    assert not mod.esta_aprovado(ruim2) and mod.esta_aprovado(conserto2)


def test_aprovacao_original_removida_nao_herda(repo: Path) -> None:
    """Sem o marcador incondicional da origem, X' não herda nada."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    mod.marcar_aprovado(original, "ok", familia="codex")
    assert mod.aprovacao_herdavel(rebaseado) is not None
    (mod.base_dir() / "aprovados" / original).unlink()
    assert mod.aprovacao_herdavel(rebaseado) is None


def test_config_desligada_prefixo_vazio(repo: Path) -> None:
    """`revisor.aprovacaoPorPatch=false`: nada é herdado."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    mod.marcar_aprovado(original, "ok", familia="codex")
    assert mod.aprovacao_herdavel(rebaseado) is not None
    _git(repo, "config", "revisor.aprovacaoPorPatch", "false")
    assert mod.prefixo_herdado([rebaseado], str(repo)) == []


def test_prefixo_para_no_primeiro_sem_heranca(repo: Path) -> None:
    """`prefixo_herdado([X', Y])` com Y novo devolve só X'."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    mod.marcar_aprovado(original, "ok", familia="codex")
    novo = _commit(repo, {"y.txt": "novo\n"}, "feat: y")
    herdados = mod.prefixo_herdado([rebaseado, novo], str(repo))
    assert [sha for sha, _dados in herdados] == [rebaseado]


def _mocks_intervalo(monkeypatch: pytest.MonkeyPatch, *,
                     ia: object) -> None:
    """Mocks comuns do push herdado: gitleaks/retomada/checks/IA/suíte/QA."""
    monkeypatch.setattr(mod, "log", lambda *a, **k: None)
    monkeypatch.setattr(mod, "notificar", lambda *a, **k: None)
    monkeypatch.setattr(mod, "autorrevisao", lambda *a, **k: False)
    monkeypatch.setattr(mod, "gitleaks_intervalo", lambda *a, **k: 0)
    monkeypatch.setattr(mod, "retomar_tentativa", lambda *a, **k: None)
    monkeypatch.setattr(mod, "classificar_risco", lambda *a, **k: ("alto", []))
    monkeypatch.setattr(mod, "rodar_checks_rapidos", lambda *a, **k: (True, ""))
    monkeypatch.setattr(mod, "rodar_checks", lambda *a, **k: (True, ""))
    monkeypatch.setattr(mod, "revisar_diff", ia)
    monkeypatch.setattr(mod, "disparar_suite_fundo_se_preciso",
                        lambda *a, **k: None)
    monkeypatch.setattr(mod, "disparar_qa", lambda *a, **k: None)


def test_intervalo_herdado_nao_chama_ia(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """X' aprovado antes via X: sem IA, marca herdado, relatório e log."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    mod.marcar_aprovado(original, "ok revisado", familia="codex")
    impressao, patch_id = mod.impressao_commit(rebaseado) or ("", "")
    assert impressao and patch_id
    _mocks_intervalo(monkeypatch, ia=_proibido("revisar_diff"))
    assert mod.revisar_intervalo([rebaseado], rebaseado, str(repo), []) == 0
    assert mod.esta_aprovado(rebaseado)
    marcador = mod._marcador_aprovado(rebaseado)
    assert marcador is not None and marcador.get("herdado_de") == original
    relatorio = mod.ler_relatorio(rebaseado)
    assert relatorio is not None
    assert original in relatorio and rebaseado in relatorio
    assert patch_id in relatorio
    dados = json.loads(
        (mod.base_dir() / "aprovados-patch" / impressao).read_text(
            encoding="utf-8"))
    assert dados["sha"] == original  # herdado não toma a origem


def test_intervalo_conteudo_diferente_chama_ia(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Conflito resolvido à mão: a IA é chamada com base no pai de X'."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    mod.marcar_aprovado(original, "ok", familia="codex")
    (repo / "x.txt").write_text("conteudo x\nlinha do conflito\n",
                                encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--amend", "--no-edit")
    alterado = _sha(repo)
    chamadas: list[tuple] = []

    def _ia(base: str, *args: object, **_kw: object) -> tuple:
        """Registra a base do diff e aprova."""
        chamadas.append((base, args))
        return ("APROVADO", "tudo certo\n--- codex-ask: x", {"codex"})

    _mocks_intervalo(monkeypatch, ia=_ia)
    assert mod.revisar_intervalo([alterado], alterado, str(repo), []) == 0
    assert chamadas and chamadas[0][0] == _sha(repo, f"{alterado}~1")
    assert mod.esta_aprovado(alterado)
    marcador = mod._marcador_aprovado(alterado)
    assert marcador is not None and marcador.get("herdado_de") is None


def test_intervalo_lote_herdado_mais_novo(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`[X', Y]`: IA vê o diff desde X' (pai de Y); X' herdado, Y normal."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    mod.marcar_aprovado(original, "ok", familia="codex")
    novo = _commit(repo, {"y.txt": "novo\n"}, "feat: y")
    chamadas: list[str] = []

    def _ia(base: str, *args: object, **_kw: object) -> tuple:
        """Registra a base do diff e aprova."""
        chamadas.append(base)
        return ("APROVADO", "tudo certo\n--- codex-ask: x", {"codex"})

    _mocks_intervalo(monkeypatch, ia=_ia)
    assert mod.revisar_intervalo([rebaseado, novo], novo, str(repo), []) == 0
    assert chamadas == [rebaseado]
    marcador_rebaseado = mod._marcador_aprovado(rebaseado)
    assert (marcador_rebaseado is not None
            and marcador_rebaseado.get("herdado_de") == original)
    assert mod.esta_aprovado(novo)
    marcador_novo = mod._marcador_aprovado(novo)
    assert marcador_novo is not None and marcador_novo.get("herdado_de") is None


def test_intervalo_avisa_a_suite_em_fundo_se_o_push_e_so_herdado(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Só o push 100% herdado pede a suíte em fundo como `so_herdados`."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    mod.marcar_aprovado(original, "ok", familia="codex")
    pedidos: list[object] = []
    _mocks_intervalo(monkeypatch, ia=lambda *a, **k: (
        "APROVADO", "tudo certo\n--- codex-ask: x", {"codex"}))
    monkeypatch.setattr(mod, "disparar_suite_fundo_se_preciso",
                        lambda *a, **k: pedidos.append(k.get("so_herdados")))
    assert mod.revisar_intervalo([rebaseado], rebaseado, str(repo), []) == 0
    novo = _commit(repo, {"y.txt": "novo\n"}, "feat: y")
    assert mod.revisar_intervalo([rebaseado, novo], novo, str(repo), []) == 0
    assert pedidos == [True, False]


def test_intervalo_herdado_com_check_falho_bloqueia(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Herdado com checks vermelhos: bloqueia e X' não fica aprovado."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    mod.marcar_aprovado(original, "ok", familia="codex")
    _mocks_intervalo(monkeypatch, ia=_proibido("revisar_diff"))
    monkeypatch.setattr(mod, "rodar_checks", lambda *a, **k: (False, "falhou"))
    monkeypatch.setattr(mod, "caminho_correcao_push",
                        lambda *args, **kw: 1)
    assert mod.revisar_intervalo([rebaseado], rebaseado, str(repo), []) != 0
    assert not mod.esta_aprovado(rebaseado)


def _cenario_condicional_rebaseado(repo: Path) -> tuple[str, str]:
    """R (requer F) e F aprovados; rebase devolve (R', F') sobre base nova."""
    base = _commit(repo, {"a.txt": "base\n"}, "base A")
    ruim = _commit(repo, {"r.txt": "ruim\n"}, "feat: r")
    conserto = _commit(repo, {"f.txt": "conserto\n"}, "fix: ajustes de r")
    mod.marcar_aprovado(conserto, "ok", familia="codex")
    mod.marcar_aprovado(ruim, "ok", familia="codex", requer=conserto)
    _git(repo, "reset", "-q", "--hard", base)
    _commit(repo, {"z.txt": "conteudo z\n"}, "feat: z")
    _git(repo, "cherry-pick", ruim, conserto)
    return _sha(repo, "HEAD~1"), _sha(repo, "HEAD")


def test_condicional_herda_com_conserto_ja_aprovado(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Conserto equivalente já aprovado sai de `novos`, mas R' ainda herda."""
    ruim2, conserto2 = _cenario_condicional_rebaseado(repo)
    # F' já aprovado via herança registrada: pendentes() o filtra do lote.
    herdados_conserto = mod.prefixo_herdado([conserto2], str(repo))
    assert [sha for sha, _d in herdados_conserto] == [conserto2]
    mod.registrar_herdados(herdados_conserto)
    assert mod.pendentes([ruim2, conserto2], conserto2) == [ruim2]
    # Sem considerar os já aprovados, a herança condicional é recusada.
    assert mod.prefixo_herdado([ruim2], str(repo)) == []
    herdados = mod.prefixo_herdado([ruim2], str(repo), [conserto2])
    assert [sha for sha, _d in herdados] == [ruim2]
    assert herdados[0][1]["requer"] == conserto2
    _mocks_intervalo(monkeypatch, ia=_proibido("revisar_diff"))
    assert mod.revisar_intervalo([ruim2], conserto2, str(repo),
                                 [conserto2]) == 0
    assert mod.aprovado_para(ruim2, conserto2)


def test_intervalo_check_primeiro_herdado_passa_so_herdados(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`check-primeiro` com push só herdado repassa `so_herdados` ao check."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    mod.marcar_aprovado(original, "ok", familia="codex")
    _git(repo, "config", "revisor.ordem", "check-primeiro")
    _mocks_intervalo(monkeypatch, ia=_proibido("revisar_diff"))
    chamadas: list[dict] = []

    def _checks(*_args: object, **kwargs: object) -> tuple[bool, str]:
        chamadas.append(dict(kwargs))
        return (True, "")

    monkeypatch.setattr(mod, "rodar_checks", _checks)
    assert mod.revisar_intervalo([rebaseado], rebaseado, str(repo), []) == 0
    assert chamadas and chamadas[0].get("so_herdados") is True
    assert mod.esta_aprovado(rebaseado)


@pytest.mark.parametrize("ordem", ["ia-primeiro", "check-primeiro"])
def test_intervalo_baixo_risco_repassa_so_herdados(
        repo: Path, monkeypatch: pytest.MonkeyPatch, ordem: str) -> None:
    """Baixo risco: check e suíte em fundo sabem se o push é só herdado."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    mod.marcar_aprovado(original, "regra", familia="regra")
    _git(repo, "config", "revisor.ordem", ordem)
    _mocks_intervalo(monkeypatch, ia=_proibido("revisar_diff"))
    monkeypatch.setattr(mod, "classificar_risco", lambda *a, **k: ("baixo", []))
    checks: list[object] = []
    fundo: list[object] = []
    monkeypatch.setattr(mod, "rodar_checks", lambda *a, **k: (
        checks.append(k.get("so_herdados")) or (True, "")))
    monkeypatch.setattr(mod, "disparar_suite_fundo_se_preciso",
                        lambda *a, **k: fundo.append(k.get("so_herdados")))
    assert mod.revisar_intervalo([rebaseado], rebaseado, str(repo), []) == 0
    novo = _commit(repo, {"y.md": "novo\n"}, "docs: y")
    assert mod.revisar_intervalo([novo], novo, str(repo), []) == 0
    assert checks == [True, False]
    assert fundo == [True, False]


def test_falha_da_suite_segue_o_commit_rebaseado(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Falha no sha antigo vale para o herdado de mesmo conteúdo, até passar."""
    base, original, z, rebaseado = _cenario_rebase(repo)
    _git(repo, "config", "revisor.check", "@ ./run.sh")
    registro = mod.base_dir() / "suite-falhou.json"
    rotulos: list[str] = []

    def _executar(_checks: object, _tmp: object, _timeout: object,
                  _pulos: object, rotulo_log: str = "check",
                  **_kw: object) -> tuple[bool, str]:
        rotulos.append(rotulo_log)
        return (len(rotulos) > 1, "")

    monkeypatch.setattr(mod, "_executar_checks", _executar)
    mod._gravar_suite_falhou(original, base, "suíte quebrou")
    assert mod._falha_ancestral(rebaseado, str(repo), z) == (original, False)
    assert mod._precisa_vaga(rebaseado, str(repo), z, so_herdados=True) is True
    assert mod.rodar_checks(rebaseado, str(repo), base=z,
                            so_herdados=True)[0] is False
    assert registro.exists()
    assert mod.rodar_checks(rebaseado, str(repo), base=z,
                            so_herdados=True)[0] is True
    assert rotulos == ["check", "check"] and not registro.exists()


def test_vaga_do_herdado_vale_a_falha_de_antes_do_rebase(repo: Path) -> None:
    """Falha no sha antigo reserva a vaga mesmo com diff só de semCheck."""
    base, original, z, rebaseado = _cenario_rebase(repo)
    _git(repo, "config", "revisor.check", "@ ./run.sh")
    _git(repo, "config", "--add", "revisor.semCheck", "x.txt")
    mod._gravar_suite_falhou(original, base, "suíte quebrou")
    topo = str(repo)
    assert mod._precisa_vaga(rebaseado, topo, z, so_herdados=True) is True
    assert mod._precisa_vaga(rebaseado, topo, z) is False


def test_falha_da_suite_nao_segue_outro_conteudo_nem_branch_viva(
        repo: Path) -> None:
    """Conteúdo diferente, commit sem impressão ou ainda em branch: não vale."""
    base, original, z, rebaseado = _cenario_rebase(repo)
    outro = _commit(repo, {"y.txt": "novo\n"}, "feat: y")
    topo = str(repo)
    assert mod._falha_rebaseada(original, rebaseado, topo, z) is True
    assert mod._falha_rebaseada(original, outro, topo, rebaseado) is False
    assert mod._falha_rebaseada("0" * 40, rebaseado, topo, z) is False
    _git(repo, "branch", "antiga", original)
    assert mod._falha_rebaseada(original, rebaseado, topo, z) is False


RELATORIO_REPROVADO = "- [ALTA] x.txt:1 — defeito\nVEREDITO: REPROVADO"


def _push_reprovado(repo: Path, monkeypatch: pytest.MonkeyPatch,
                    sha: str) -> list[tuple]:
    """Reprova `sha` pela IA; devolve as chamadas a `caminho_correcao_push`."""
    correcoes: list[tuple] = []
    _mocks_intervalo(monkeypatch, ia=lambda *a, **k: (
        "REPROVADO", RELATORIO_REPROVADO, {"codex"}))
    monkeypatch.setattr(mod, "caminho_correcao_push",
                        lambda *a, **k: correcoes.append(a) or 1)
    assert mod.revisar_intervalo([sha], sha, str(repo), []) == 1
    monkeypatch.setattr(mod, "revisar_diff", _proibido("revisar_diff"))
    return correcoes


def _ia_aprova(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    """Troca a IA por uma que aprova e registra as chamadas."""
    chamadas: list[tuple] = []
    monkeypatch.setattr(mod, "revisar_diff", lambda *a, **k: (
        chamadas.append(a) or ("APROVADO", "ok\n--- codex-ask: x", {"codex"})))
    return chamadas


def test_reprovacao_identica_rebaseada_nao_chama_ia(
        repo: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """X reprovado; X' (rebase limpo) herda o relatório e segue ao corretor."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    correcoes = _push_reprovado(repo, monkeypatch, original)
    assert mod.revisar_intervalo([rebaseado], rebaseado, str(repo), []) == 1
    assert mod.ler_relatorio(rebaseado) == RELATORIO_REPROVADO
    assert [(c[0], c[1], c[2]) for c in correcoes] == [
        ([original], original, RELATORIO_REPROVADO),
        ([rebaseado], rebaseado, RELATORIO_REPROVADO)]
    assert f"idênticos aos de {original[:7]}" in capsys.readouterr().out
    registro = mod._ler_json(mod._arquivo_reprovacao_patch([rebaseado]))
    assert registro["ponta"] == original
    chamadas = _ia_aprova(monkeypatch)
    assert mod.revisar_intervalo([rebaseado], rebaseado, str(repo), []) == 0
    assert len(chamadas) == 1


def test_reprovacao_grupo_rebaseado_reaproveita_relatorio(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    fim_novo = _commit(repo, {"y.txt": "y"}, "feat: y")
    _git(repo, "checkout", "-q", original)
    _git(repo, "cherry-pick", fim_novo)
    chamadas = []

    def revisar(*args, shas, **kwargs):
        if len(shas) > 1:
            return "GRANDE_DEMAIS", "", set()
        chamadas.append(shas)
        return "REPROVADO", RELATORIO_REPROVADO, {"codex"}

    _mocks_intervalo(monkeypatch, ia=revisar)
    monkeypatch.setattr(mod, "grupos_do_push", lambda lote: [[s] for s in lote])
    for inicio, fim in [(original, _sha(repo)), (rebaseado, fim_novo)]:
        assert mod.revisar_intervalo([inicio, fim], fim, str(repo), []) == 1
        assert mod.ler_relatorio(inicio) == RELATORIO_REPROVADO
    assert chamadas == [[original]]


def test_reprovacao_falha_ao_ler_aprovacao_da_origem(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    _push_reprovado(repo, monkeypatch, original)
    monkeypatch.setattr(mod, "esta_aprovado", _proibido_os)
    assert mod.reprovacao_herdavel([rebaseado], rebaseado) is None


@pytest.mark.parametrize("mudanca", ["conteudo", "mensagem", "config", "ilegivel"])
def test_reprovacao_nao_herdada_chama_ia(
        repo: Path, monkeypatch: pytest.MonkeyPatch, mudanca: str) -> None:
    """Conteúdo/mensagem novos, config desligada ou registro ruim: IA roda."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    _push_reprovado(repo, monkeypatch, original)
    if mudanca == "conteudo":
        (repo / "x.txt").write_text("conteudo x corrigido\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "--amend", "--no-edit")
    elif mudanca == "mensagem":
        _git(repo, "commit", "-q", "--amend", "-m", "feat: x\n\nAceite:\n1. ok")
    elif mudanca == "config":
        _git(repo, "config", "revisor.aprovacaoPorPatch", "false")
    else:
        for arquivo in (mod.base_dir() / "reprovados-patch").iterdir():
            arquivo.write_text("{quebrado", encoding="utf-8")
    ponta = _sha(repo)
    chamadas = _ia_aprova(monkeypatch)
    assert mod.revisar_intervalo([ponta], ponta, str(repo), []) == 0
    assert len(chamadas) == 1 and mod.esta_aprovado(ponta)


def test_reprovacao_mesmo_sha_ou_origem_aprovada_nao_herda(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """O mesmo sha é revisado de novo; origem aprovada depois não reprova X'."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    _push_reprovado(repo, monkeypatch, original)
    assert mod.reprovacao_herdavel([original], original) is None
    assert mod.reprovacao_herdavel([], rebaseado) is None
    mod.marcar_aprovado(original, "ok", familia="codex")
    assert mod.reprovacao_herdavel([rebaseado], rebaseado) is None
    assert mod.revisar_intervalo([rebaseado], rebaseado, str(repo), []) == 0


def test_reprovacao_do_check_nao_vira_registro(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Só reprovação da IA é guardada; falha de check não bloqueia X'."""
    _base, original, _z, _rebaseado = _cenario_rebase(repo)
    _mocks_intervalo(monkeypatch, ia=lambda *a, **k: (
        "APROVADO", "ok\n--- codex-ask: x", {"codex"}))
    monkeypatch.setattr(mod, "rodar_checks",
                        lambda *a, **k: (False, "- [ALTA] check — falhou"))
    monkeypatch.setattr(mod, "caminho_correcao_push", lambda *a, **k: 1)
    assert mod.revisar_intervalo([original], original, str(repo), []) == 1
    assert not (mod.base_dir() / "reprovados-patch").exists()


def test_reprovacao_sem_impressao_nao_grava(repo: Path) -> None:
    """Commit raiz não tem impressão: nada é gravado nem herdado."""
    raiz = _commit(repo, {"a.txt": "base\n"}, "base A")
    mod.gravar_reprovacao_patch([raiz], raiz, RELATORIO_REPROVADO)
    assert not (mod.base_dir() / "reprovados-patch").exists()
    assert mod.reprovacao_herdavel([raiz], "outro") is None


def test_faxina_remove_reprovacao_por_patch_velha(repo: Path) -> None:
    """Faxina apaga registro velho de `reprovados-patch/` e mantém o recente."""
    _git(repo, "config", "revisor.retencaoEstadoDias", "1")
    pasta = mod.base_dir() / "reprovados-patch"
    pasta.mkdir(parents=True, exist_ok=True)
    velha, nova = pasta / "velha", pasta / "nova"
    for arquivo in (velha, nova):
        arquivo.write_text("{}\n", encoding="utf-8")
    antigo = time.time() - 3 * 86400
    os.utime(velha, (antigo, antigo))
    mod.faxina_repo(str(repo))
    assert not velha.exists() and nova.exists()


def test_reprovacao_mesmo_sha_reenviado_chama_ia(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reenvio do mesmo sha reprovado é revisado de novo, não herdado."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    _push_reprovado(repo, monkeypatch, original)
    _push_reprovado(repo, monkeypatch, _z)  # 2º registro na pasta já criada
    assert len(list((mod.base_dir() / "reprovados-patch").iterdir())) == 2
    chamadas = _ia_aprova(monkeypatch)
    assert mod.revisar_intervalo([original], original, str(repo), []) == 0
    assert len(chamadas) == 1


def test_reprovacao_falha_de_gravacao_ou_leitura_nao_derruba(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Disco ou git falhando: vai ao log na gravação e vira None na leitura."""
    _base, original, _z, rebaseado = _cenario_rebase(repo)
    avisos: list[str] = []
    monkeypatch.setattr(mod, "log", avisos.append)
    _git(repo, "config", "revisor.aprovacaoPorPatch", "false")
    mod.gravar_reprovacao_patch([original], original, RELATORIO_REPROVADO)
    assert not (mod.base_dir() / "reprovados-patch").exists() and not avisos
    _git(repo, "config", "revisor.aprovacaoPorPatch", "true")
    monkeypatch.setattr(mod.os, "replace", _proibido_os)
    mod.gravar_reprovacao_patch([original], original, RELATORIO_REPROVADO)
    assert avisos == ["reprovação por patch não gravada: disco cheio"]
    monkeypatch.setattr(mod, "impressao_commit", _proibido_os)
    assert mod.reprovacao_herdavel([rebaseado], rebaseado) is None


def _proibido_os(*_args: object, **_kwargs: object):
    raise OSError("disco cheio")
