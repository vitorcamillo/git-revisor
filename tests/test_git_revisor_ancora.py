"""Testes da âncora entre pushes e do aceite só dos commits novos.

Fixture de repositório git real (mesmo padrão de `test_git_revisor_aceite.py`);
nunca chama IA real: `revisar_por_partes` é sempre substituído por fake.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import time
from contextlib import ExitStack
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


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Repositório git temporário com o revisor desligado, como cwd."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    caminho = tmp_path / "repo"
    caminho.mkdir()
    _git(caminho, "init", "-q")
    _git(caminho, "config", "user.email", "teste@exemplo.invalid")
    _git(caminho, "config", "user.name", "Teste")
    _git(caminho, "config", "revisor.enabled", "false")
    monkeypatch.chdir(caminho)
    return caminho


# ---------------------------------------------------------- gravar/ler âncora

def test_gravar_ler_ancora_truncamento_ausente_e_json_invalido(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Grava e lê; corta em MAX_RELATORIO; ausente/JSON inválido -> None."""
    base = _commit(repo, {"a.txt": "1\n"}, "base")
    ponta = _commit(repo, {"a.txt": "2\n"}, "ponta")
    assert mod.ler_ancora(base, ponta) is None
    mod.gravar_ancora(base, ponta, "relatório original")
    assert mod.ler_ancora(base, ponta) == "relatório original"
    monkeypatch.setattr(mod, "MAX_RELATORIO", 20)
    mod.gravar_ancora(base, ponta, "x" * 100)
    assert mod.ler_ancora(base, ponta) == "x" * 20
    arquivo = mod._arquivo_ancora(base, ponta)
    arquivo.write_text("{isto não é json", encoding="utf-8")
    assert mod.ler_ancora(base, ponta) is None


def test_ancora_por_arvore_encontra_sha_amendado(repo: Path) -> None:
    """Amend sem mudar conteúdo (mesma árvore) acha a âncora do sha antigo."""
    sha = _commit(repo, {"a.txt": "1\n"}, "feat: original")
    base = mod.pai1_ou_vazio(sha)
    mod.gravar_ancora(base, sha, "relatório por árvore")
    _git(repo, "commit", "--amend", "-q", "-m", "feat: outro")
    novo = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert novo != sha
    assert mod.arvore_de(novo) == mod.arvore_de(sha)
    assert mod.ler_ancora(base, novo) == "relatório por árvore"
    assert mod.buscar_ancora([novo], base) == (novo, "relatório por árvore", "")


# ------------------------------------------------------------ linhas_alteradas

def test_linhas_alteradas_intervalo_e_linha_unica(repo: Path) -> None:
    """Modificação de duas linhas seguidas e de uma linha isolada."""
    base = _commit(repo, {"f.txt": "".join(f"l{i}\n" for i in range(1, 11))},
                   "base")
    ponta = _commit(repo, {"f.txt":
                           "l1\nX2\nX3\nl4\nl5\nl6\nX7\nl8\nl9\nl10\n"},
                    "muda")
    assert mod.linhas_alteradas(base, ponta) == "f.txt: 2-3, 7"


def test_linhas_alteradas_so_remocao(repo: Path) -> None:
    """Linha só removida vira `remoção após a linha N`."""
    base = _commit(repo, {"r.txt": "a\nb\nc\n"}, "base")
    ponta = _commit(repo, {"r.txt": "a\nc\n"}, "remove b")
    assert mod.linhas_alteradas(base, ponta) == (
        "r.txt: remoção após a linha 1")


def test_linhas_alteradas_arquivo_novo(repo: Path) -> None:
    """Arquivo novo traz os intervalos da versão da ponta."""
    base = _commit(repo, {"base.txt": "0\n"}, "base")
    ponta = _commit(repo, {"base.txt": "0\n", "novo.txt": "x\ny\n"}, "novo")
    assert mod.linhas_alteradas(base, ponta) == "novo.txt: 1-2"


@pytest.mark.parametrize("conteudo", ["a\nb\n", ""])
def test_linhas_alteradas_arquivo_removido(repo: Path, conteudo: str) -> None:
    """Arquivo removido aparece como `nome: arquivo removido`."""
    base = _commit(repo, {"vai.txt": conteudo, "fica.txt": "z\n"}, "base")
    (repo / "vai.txt").unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "remove")
    ponta = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert mod.linhas_alteradas(base, ponta) == "vai.txt: arquivo removido"


def test_linhas_alteradas_rename_sem_mudanca(repo: Path) -> None:
    """Rename sem mudança de conteúdo aparece como `sem mudança de linhas`."""
    _git(repo, "config", "diff.renames", "true")
    base = _commit(repo, {"antigo.txt": "conteudo\n"}, "base")
    _git(repo, "mv", "antigo.txt", "novo.txt")
    _git(repo, "commit", "-q", "-m", "renomeia")
    ponta = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert mod.linhas_alteradas(base, ponta) == (
        "novo.txt: sem mudança de linhas")


def test_linhas_alteradas_sem_mudanca_e_grande_demais(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Mesma árvore -> ""; texto acima de MAX_LINHAS_ALTERADAS -> None."""
    base = _commit(repo, {"a.txt": "1\n"}, "base")
    assert mod.linhas_alteradas(base, base) == ""
    ponta = _commit(repo, {"a.txt": "2\n"}, "muda")
    monkeypatch.setattr(mod, "MAX_LINHAS_ALTERADAS", 5)
    assert mod.linhas_alteradas(base, ponta) is None


# ------------------------------------------------------------- buscar_ancora

def _historico_com_ancoras(repo: Path) -> tuple[str, str, str, str]:
    """Base comum e três commits; âncoras gravadas para c1 e c2."""
    base = _commit(repo, {"base.txt": "0\n"}, "base")
    c1 = _commit(repo, {"a.txt": "1\n"}, "um")
    c2 = _commit(repo, {"b.txt": "2\n"}, "dois")
    c3 = _commit(repo, {"c.txt": "3\n"}, "três")
    mod.gravar_ancora(base, c1, "rel um")
    mod.gravar_ancora(base, c2, "rel dois")
    return base, c1, c2, c3


def test_timeout_do_delta_volta_a_revisao_completa(repo, monkeypatch):
    base, c1, c2, c3 = _historico_com_ancoras(repo)
    git = mod.git

    def timeout(args, **kwargs):
        if "-U0" in args:
            raise subprocess.TimeoutExpired("git", 30)
        return git(args, **kwargs)

    monkeypatch.setattr(mod, "git", timeout)
    assert mod.linhas_alteradas(c2, c3) is None
    assert mod.buscar_ancora([c1, c2, c3], base) is None


def test_restaurar_arvore_preserva_aceite_posterior(repo):
    base, c1, c2, c3 = _historico_com_aceite(repo)
    mod.gravar_ancora(base, c2, "relatório")
    (repo / "c.txt").unlink()
    c4 = _commit(repo, {}, "restaura\n\nAceite:\n1. critério quatro")
    shas = [c1, c2, c3, c4]
    ancora = mod.buscar_ancora(shas, base)
    assert ancora == (c2, "relatório", "")
    aceite = mod.aceite_da_intencao(mod.kw_ancorado(ancora, shas, c4)["intencao"])
    assert "critério três" in aceite and "critério quatro" in aceite


def test_buscar_ancora_devolve_o_mais_novo(repo: Path) -> None:
    """Entre shas ancorados, devolve o mais novo e as linhas até a ponta."""
    base, c1, c2, c3 = _historico_com_ancoras(repo)
    ancora = mod.buscar_ancora([c1, c2, c3], base, str(repo))
    assert ancora is not None
    sha, relatorio, linhas = ancora
    assert sha == c2
    assert relatorio == "rel dois"
    assert "c.txt" in linhas


def test_buscar_ancora_none_por_base_config_e_pasta(
        repo: Path) -> None:
    """Base diferente, `revisor.ancora false` ou sem pasta -> None."""
    base, c1, c2, c3 = _historico_com_ancoras(repo)
    assert mod.buscar_ancora([c1, c2, c3], c1, str(repo)) is None
    _git(repo, "config", "revisor.ancora", "false")
    assert mod.buscar_ancora([c1, c2, c3], base, str(repo)) is None
    _git(repo, "config", "--unset", "revisor.ancora")
    shutil.rmtree(mod.base_dir() / "ancoras")
    assert mod.buscar_ancora([c1, c2, c3], base, str(repo)) is None


def test_buscar_ancora_linhas_grandes_demais(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Lista de linhas alteradas acima do teto -> revisão completa (None)."""
    base, c1, c2, c3 = _historico_com_ancoras(repo)
    monkeypatch.setattr(mod, "MAX_LINHAS_ALTERADAS", 1)
    assert mod.buscar_ancora([c1, c2, c3], base, str(repo)) is None


# -------------------------------------------------------------- kw_ancorado

def _historico_com_aceite(repo: Path) -> tuple[str, str, str, str]:
    """Base e três commits, cada um com um critério de aceite próprio."""
    base = _commit(repo, {"base.txt": "0\n"}, "base")
    c1 = _commit(repo, {"a.txt": "1\n"},
                 "feat: um\n\nAceite:\n1. critério um\n")
    c2 = _commit(repo, {"b.txt": "2\n"},
                 "feat: dois\n\nAceite:\n1. critério dois\n")
    c3 = _commit(repo, {"c.txt": "3\n"},
                 "feat: três\n\nAceite:\n1. critério três\n")
    return base, c1, c2, c3


def test_kw_ancorado_sem_ancora_e_com_ancora_no_meio(repo: Path) -> None:
    """Sem âncora {}; com âncora: relatório, delta e aceite só dos commits posteriores."""
    base, c1, c2, c3 = _historico_com_aceite(repo)
    assert mod.kw_ancorado(None, [c1, c2, c3], c3) == {}
    mod.gravar_ancora(base, c2, "relatório anterior")
    ancora = mod.buscar_ancora([c1, c2, c3], base, str(repo))
    assert ancora is not None and ancora[0] == c2
    extra = mod.kw_ancorado(ancora, [c1, c2, c3], c3)
    assert extra["relatorio_anterior"] == "relatório anterior"
    assert extra["delta_correcao"].startswith("Linhas novas ou alteradas")
    assert "c.txt" in extra["delta_correcao"]
    intencao = extra["intencao"]
    assert mod.MARCADOR_ACEITE in intencao
    bloco_aceite = mod.aceite_da_intencao(intencao)
    assert "critério três" in bloco_aceite
    assert "critério um" not in bloco_aceite
    assert "critério dois" not in bloco_aceite
    # multipartes: a conferência recebe o mesmo bloco (aceite_da_intencao)
    conferencia = mod.montar_prompt_conferencia(
        str(repo), c3[:7], bloco_aceite, ["c.txt"], 2)
    assert "critério três" in conferencia
    assert "critério dois" not in conferencia


def test_kw_ancorado_no_ultimo_commit_nao_cobra_aceite(repo: Path) -> None:
    """Âncora na ponta: nenhum commit depois, intenção sem bloco de aceite."""
    base, _c1, _c2, c3 = _historico_com_aceite(repo)
    mod.gravar_ancora(base, c3, "relatório na ponta")
    ancora = mod.buscar_ancora([c3], base, str(repo))
    assert ancora is not None and ancora[0] == c3
    extra = mod.kw_ancorado(ancora, [c3], c3)
    assert mod.MARCADOR_ACEITE not in extra["intencao"]
    assert extra["delta_correcao"].endswith(":\n(nenhuma linha mudou desde a revisão anterior)")


# ------------------------------------------------------- intencao_commits

def test_intencao_commits_aceite_de_vazio_e_none(repo: Path) -> None:
    """`aceite_de=[]` não cobra critério; `aceite_de=None` usa `shas`."""
    sha = _commit(repo, {"a.txt": "1\n"},
                  "feat: x\n\nAceite:\n1. regra a\n")
    sem = mod.intencao_commits([sha], aceite_de=[])
    assert mod.MARCADOR_ACEITE not in sem
    com = mod.intencao_commits([sha], aceite_de=None)
    assert mod.MARCADOR_ACEITE in com
    assert "regra a" in com.split(mod.MARCADOR_ACEITE, 1)[1]


# ------------------------------------------------- integração _revisar_intervalo

def _executar_intervalo(
        repo: Path, ponta: str, monkeypatch: pytest.MonkeyPatch,
        retorno_ia: tuple[str, str, set[str]],
        check_final: tuple[bool, str] = (True, ""),
) -> tuple[int, list[dict], str]:
    """Roda `_revisar_intervalo` com IA/checks/correção falsos; captura kwargs."""
    chamadas: list[dict] = []

    def fake_partes(texto: str, topo: str, commits: str, **kw) -> tuple[str, str, set[str]]:
        chamadas.append({"texto": texto, "topo": topo, "commits": commits, **kw})
        return retorno_ia

    monkeypatch.setattr(mod, "revisar_por_partes", fake_partes)
    monkeypatch.setattr(mod, "gitleaks_intervalo", lambda *a, **k: 0)
    monkeypatch.setattr(mod, "prefixo_herdado", lambda *a, **k: [])
    monkeypatch.setattr(mod, "ordem_revisao", lambda *a, **k: "ia-primeiro")
    monkeypatch.setattr(mod, "classificar_risco", lambda *a, **k: ("normal", []))
    monkeypatch.setattr(mod, "rodar_checks_rapidos", lambda *a, **k: (True, ""))
    monkeypatch.setattr(mod, "rodar_checks", lambda *a, **k: check_final)
    monkeypatch.setattr(mod, "caminho_correcao_push", lambda *a, **k: 1)
    monkeypatch.setattr(mod, "log", lambda *a, **k: None)
    base = mod.pai1_ou_vazio(ponta)
    with ExitStack() as reserva:
        codigo = mod._revisar_intervalo(
            reserva, [ponta], ponta, str(repo), None, None, None, None,
            None, None)
    return codigo, chamadas, base


def test_revisar_intervalo_ancora_apos_reprovacao_da_ia(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """1ª rodada sem âncora revisa completo e grava; 2ª recebe âncora e delta."""
    base = _commit(repo, {"a.txt": "1\n"}, "base")
    ponta = _commit(repo, {"a.txt": "2\n"}, "feat: muda")
    rel = "- [MEDIA] x\nVEREDITO: REPROVADO"
    codigo, chamadas, base_calc = _executar_intervalo(
        repo, ponta, monkeypatch, ("REPROVADO", rel, {"codex"}))
    assert base_calc == base
    assert codigo == 1
    assert "relatorio_anterior" not in chamadas[0]
    assert "delta_correcao" not in chamadas[0]
    assert mod.ler_ancora(base, ponta) == rel

    codigo2, chamadas2, _ = _executar_intervalo(
        repo, ponta, monkeypatch, ("REPROVADO", rel, {"codex"}))
    assert codigo2 == 1
    assert chamadas2[0]["relatorio_anterior"] == rel
    assert chamadas2[0]["delta_correcao"].startswith(
        "Linhas novas ou alteradas")


def test_falha_de_check_nao_grava_ancora(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """IA aprova, check final falha: o relatório do check não vira âncora."""
    base = _commit(repo, {"a.txt": "1\n"}, "base")
    ponta = _commit(repo, {"a.txt": "2\n"}, "feat: muda")
    rel_check = ("- [ALTA] check — comando `x` falhou (exit 1) — corrija\n"
                 "VEREDITO: REPROVADO")
    codigo, chamadas, _ = _executar_intervalo(
        repo, ponta, monkeypatch,
        ("APROVADO", "ok\nVEREDITO: APROVADO", {"codex"}),
        check_final=(False, rel_check))
    assert codigo == 1
    assert chamadas and "relatorio_anterior" not in chamadas[0]
    assert mod.ler_ancora(base, ponta) is None


# --------------------------------------------------------------- textos

def test_textos_aceite_nao_conferido_fora_do_total() -> None:
    """Critério não conferir não gera linha; ACEITE usa `<atendidos>/<conferidos>`."""
    conferencia = mod.montar_prompt_conferencia(
        "repo", "abc1234", "1. regra a", ["a.txt"], 2)
    assert "não foi possível conferir" not in conferencia
    assert "fica fora do total" in conferencia
    assert "ACEITE: <atendidos>/<conferidos>" in conferencia
    intencao = (f"== abc1234 ==\nfeat: x\n\n{mod.MARCADOR_ACEITE}\n"
                "1. [abc1234] regra a")
    prompt = mod.montar_prompt("DIFFXYZ", "repo", "abc1234",
                               intencao=intencao)
    assert "registre como BAIXA" not in prompt
    assert "fica fora do total do ACEITE" in prompt
    assert "ACEITE: <atendidos>/<conferidos>" in prompt


# --------------------------------------------------------------- faxina

def test_faxina_repo_remove_ancora_velha(repo: Path) -> None:
    """Faxina remove arquivo velho de `ancoras/` e mantém o recente."""
    _git(repo, "config", "revisor.retencaoEstadoDias", "1")
    pasta = mod.base_dir() / "ancoras"
    pasta.mkdir(parents=True, exist_ok=True)
    velha = pasta / "velha.json"
    nova = pasta / "nova.json"
    velha.write_text("{}\n", encoding="utf-8")
    nova.write_text("{}\n", encoding="utf-8")
    antigo = time.time() - 3 * 86400
    os.utime(velha, (antigo, antigo))
    cont = mod.faxina_repo(str(repo))
    assert not velha.exists()
    assert nova.exists()
    assert cont["estado"] >= 1


# ------------------------------------------------ ponta, grupos e correção

def test_buscar_ancora_ponta_explicita_alem_dos_shas(repo: Path) -> None:
    """Com `ponta` (ex.: commits herdados no fim), as linhas vão até ela."""
    base, c1, c2, c3 = _historico_com_ancoras(repo)
    ancora = mod.buscar_ancora([c1, c2], base, str(repo), ponta=c3)
    assert ancora is not None and ancora[0] == c2
    assert "c.txt" in ancora[2]
    sem_ponta = mod.buscar_ancora([c1, c2], base, str(repo))
    assert sem_ponta is not None and sem_ponta[2] == ""


def test_grupo_reprovado_grava_ancora_e_proximo_push_ancora_o_grupo(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Diff grande demais: o grupo reprovado grava âncora; o grupo do push
    seguinte (mesma base) é revisado ancorado."""
    base = _commit(repo, {"a.txt": "1\n"}, "base")
    ponta = _commit(repo, {"a.txt": "2\n"}, "feat: muda")
    rel = "- [MEDIA] y\nVEREDITO: REPROVADO"
    chamadas: list[dict] = []
    respostas: list[tuple[str, str, set[str]]] = []

    def fake_partes(texto, topo, commits, **kw):
        chamadas.append(kw)
        return respostas.pop(0)

    monkeypatch.setattr(mod, "revisar_por_partes", fake_partes)
    monkeypatch.setattr(mod, "grupos_do_push", lambda novos: [list(novos)])
    monkeypatch.setattr(mod, "gitleaks_intervalo", lambda *a, **k: 0)
    monkeypatch.setattr(mod, "prefixo_herdado", lambda *a, **k: [])
    monkeypatch.setattr(mod, "ordem_revisao", lambda *a, **k: "ia-primeiro")
    monkeypatch.setattr(mod, "classificar_risco", lambda *a, **k: ("normal", []))
    monkeypatch.setattr(mod, "rodar_checks_rapidos", lambda *a, **k: (True, ""))
    monkeypatch.setattr(mod, "rodar_checks", lambda *a, **k: (True, ""))
    monkeypatch.setattr(mod, "caminho_correcao_push", lambda *a, **k: 1)
    monkeypatch.setattr(mod, "log", lambda *a, **k: None)

    def rodar() -> int:
        with ExitStack() as reserva:
            return mod._revisar_intervalo(
                reserva, [ponta], ponta, str(repo), None, None, None, None,
                None, None)

    respostas[:] = [("GRANDE_DEMAIS", "", set()), ("REPROVADO", rel, {"codex"})]
    assert rodar() == 1
    assert "relatorio_anterior" not in chamadas[1]
    assert mod.ler_ancora(base, ponta) == rel

    chamadas.clear()
    respostas[:] = [("GRANDE_DEMAIS", "", set()), ("REPROVADO", rel, {"codex"})]
    assert rodar() == 1
    assert chamadas[1]["relatorio_anterior"] == rel
    assert chamadas[1]["delta_correcao"].startswith("Linhas novas ou alteradas")


def _mock_fluxo(monkeypatch: pytest.MonkeyPatch, rel: str) -> None:
    """Fluxo de correção com IA reprovando e worker/checks falsos."""
    monkeypatch.setattr(mod, "revisar_por_partes",
                        lambda *a, **k: ("REPROVADO", rel, {"codex"}))
    monkeypatch.setattr(mod, "log", lambda *a, **k: None)
    monkeypatch.setattr(mod, "notificar", lambda *a, **k: None)
    monkeypatch.setattr(mod, "classificar_risco", lambda *a, **k: ("baixo", []))
    monkeypatch.setattr(mod, "ordem_revisao", lambda *a, **k: "check-primeiro")
    monkeypatch.setattr(mod, "esta_aprovado", lambda *a, **k: False)
    monkeypatch.setattr(mod, "rodar_checks", lambda *a, **k: (True, ""))
    monkeypatch.setattr(mod, "rodar_checks_rapidos", lambda *a, **k: (True, ""))
    monkeypatch.setattr(mod, "guardar_tentativa", lambda *a, **k: None)


def test_fluxo_correcao_rodada_reprovada_grava_ancora(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rodada de correção reprovada pela IA grava âncora (base original → novo)."""
    rel = "- [MEDIA] z\nVEREDITO: REPROVADO"
    _mock_fluxo(monkeypatch, rel)
    _commit(repo, {"base.txt": "0\n"}, "base")
    sha = _commit(repo, {"a.txt": "1\n"}, "feat: x")
    novo = _commit(repo, {"a.txt": "2\n"}, "fix: correcao")
    monkeypatch.setattr(mod, "retomar_tentativa", lambda *a, **k: None)
    monkeypatch.setattr(mod, "rodadas_max", lambda: 1)
    monkeypatch.setattr(mod, "tentativa_correcao",
                        lambda *a, **k: (novo, "codex"))
    assert mod.fluxo_correcao(sha, "relatorio", str(repo)) == 1
    assert mod.ler_ancora(mod.pai1_ou_vazio(sha), novo) == rel


def test_fluxo_correcao_retomada_reprovada_grava_ancora(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Retomada reprovada grava âncora (base original → tentativa guardada)."""
    rel = "- [MEDIA] w\nVEREDITO: REPROVADO"
    _mock_fluxo(monkeypatch, rel)
    _commit(repo, {"base.txt": "0\n"}, "base")
    sha = _commit(repo, {"a.txt": "1\n"}, "feat: x")
    anterior = _commit(repo, {"a.txt": "2\n"}, "fix: guardada")
    monkeypatch.setattr(mod, "retomar_tentativa", lambda *a, **k: anterior)
    monkeypatch.setattr(mod, "rodadas_max", lambda: 0)
    assert mod.fluxo_correcao(sha, "relatorio", str(repo)) == 1
    assert mod.ler_ancora(mod.pai1_ou_vazio(sha), anterior) == rel


def test_fluxo_correcao_falha_de_check_nao_grava_ancora(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rodada barrada pelo check (sem IA) não grava âncora."""
    rel = "- [MEDIA] z\nVEREDITO: REPROVADO"
    _mock_fluxo(monkeypatch, rel)
    monkeypatch.setattr(mod, "rodar_checks", lambda *a, **k: (
        False, "- [ALTA] check — falhou\nVEREDITO: REPROVADO"))
    monkeypatch.setattr(mod, "rodar_checks_rapidos", lambda *a, **k: (
        False, "- [ALTA] check — falhou\nVEREDITO: REPROVADO"))
    _commit(repo, {"base.txt": "0\n"}, "base")
    sha = _commit(repo, {"a.txt": "1\n"}, "feat: x")
    novo = _commit(repo, {"a.txt": "2\n"}, "fix: correcao")
    monkeypatch.setattr(mod, "retomar_tentativa", lambda *a, **k: None)
    monkeypatch.setattr(mod, "rodadas_max", lambda: 1)
    monkeypatch.setattr(mod, "tentativa_correcao",
                        lambda *a, **k: (novo, "codex"))
    assert mod.fluxo_correcao(sha, "relatorio", str(repo)) == 1
    assert mod.ler_ancora(mod.pai1_ou_vazio(sha), novo) is None


def _commit_binario(repo: Path, nome: str, dados: bytes | None,
                    mensagem: str) -> str:
    """Grava (ou remove, com None) um arquivo binário e commita."""
    caminho = repo / nome
    if dados is None:
        caminho.unlink()
    else:
        caminho.write_bytes(dados)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", mensagem)
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def test_linhas_alteradas_binario_alterado_e_removido(repo: Path) -> None:
    """Binário modificado vira `binário alterado`; removido, `arquivo removido`."""
    base = _commit_binario(repo, "img.bin", b"\x00\x01\x02" * 10, "base")
    muda = _commit_binario(repo, "img.bin", b"\x00\x09\x02" * 10, "muda")
    assert mod.linhas_alteradas(base, muda) == "img.bin: binário alterado"
    some = _commit_binario(repo, "img.bin", None, "remove")
    assert mod.linhas_alteradas(muda, some) == "img.bin: arquivo removido"


def test_ler_ancora_relatorio_em_branco_e_none(repo: Path) -> None:
    """Relatório só de espaços é gravado em branco e lido como None."""
    base = _commit(repo, {"a.txt": "1\n"}, "base")
    ponta = _commit(repo, {"a.txt": "2\n"}, "ponta")
    mod.gravar_ancora(base, ponta, "   \n")
    assert mod.ler_ancora(base, ponta) is None


def test_linhas_alteradas_espaco_acento_e_b_no_caminho(repo: Path) -> None:
    """Caminhos com espaço e acento são parseados; remoções aparecem corretas."""
    (repo / "dir b").mkdir()
    _commit(repo, {"dir b/x.txt": "1\n2\n", "ç.txt": "1\n"}, "base")
    base = _commit_binario(repo, "dir b/img.bin", b"\x00\x01" * 8, "bin")
    _commit(repo, {"dir b/x.txt": "1\nX\n", "ç.txt": "Z\n"}, "muda")
    ponta = _commit_binario(repo, "dir b/img.bin", None, "remove bin")
    assert mod.linhas_alteradas(base, ponta) == (
        "dir b/img.bin: arquivo removido\ndir b/x.txt: 2\nç.txt: 1")
    (repo / "dir b/x.txt").unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "remove txt")
    p2 = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert mod.linhas_alteradas(ponta, p2) == "dir b/x.txt: arquivo removido"


def test_linhas_alteradas_caminho_citado_devolve_none(repo: Path) -> None:
    """Caminho com aspas (git cita) impede o parse e devolve None."""
    base = _commit(repo, {'q"uote.txt': "a\n"}, "base")
    ponta = _commit(repo, {'q"uote.txt': "b\n"}, "ponta")
    assert mod.linhas_alteradas(base, ponta) is None


def test_linhas_alteradas_varios_arquivos_e_teto_exato(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Vários arquivos em ordem; texto no teto exato ainda é aceito."""
    base = _commit(repo, {"a.txt": "1\n", "b.txt": "1\n"}, "base")
    ponta = _commit(repo, {"a.txt": "2\n", "b.txt": "2\n"}, "ponta")
    texto = mod.linhas_alteradas(base, ponta)
    assert texto == "a.txt: 1\nb.txt: 1"
    monkeypatch.setattr(mod, "MAX_LINHAS_ALTERADAS",
                        len(texto.encode("utf-8")))
    assert mod.linhas_alteradas(base, ponta) == texto


def test_linhas_alteradas_git_falha_devolve_none(repo: Path) -> None:
    """Sha inexistente: o git falha e a revisão volta a ser completa."""
    base = _commit(repo, {"a.txt": "1\n"}, "base")
    assert mod.linhas_alteradas(base, "f" * 40) is None


def test_linhas_alteradas_rename_sem_mais_e_conteudo_parecido_com_cabecalho(
        repo: Path) -> None:
    """Rename puro/binário com " b/" no nome e conteúdo `++ b/x` não confundem o parse."""
    _commit(repo, {"a.txt": "1\n", "p.txt": "a\n",
                   "x.txt": "".join(f"x{i}\n" for i in range(1, 11)),
                   "m.txt": "".join(f"m{i}\n" for i in range(1, 11))}, "textos")
    base = _commit_binario(repo, "x.bin", bytes(range(256)) * 12, "base")
    os.chmod(repo / "a.txt", 0o755)
    for pasta in ("q b", "s b", "t b"):
        (repo / pasta).mkdir()
    _git(repo, "mv", "x.txt", "q b/a.txt")
    _git(repo, "mv", "m.txt", "s b/n.txt")
    _git(repo, "mv", "x.bin", "t b/x.bin")
    n = repo / "s b/n.txt"
    n.write_text(n.read_text(encoding="utf-8").replace("m5\n", "M5\n"), encoding="utf-8")
    with open(repo / "t b/x.bin", "ab") as fh:
        fh.write(b"zz")
    (repo / "p.txt").write_text("a\n++ b/falso.txt\n++ /dev/null\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "ponta")
    ponta = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert mod.linhas_alteradas(base, ponta) == (
        "a.txt: sem mudança de linhas\np.txt: 2-3\nq b/a.txt: sem mudança de linhas\n"
        "s b/n.txt: 5\nt b/x.bin: binário alterado")


def test_gravar_ancora_corta_utf8_e_grava_metadados(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Corte no meio de um caractere descarta o pedaço; base/ponta/quando ficam no JSON."""
    base = _commit(repo, {"a.txt": "1\n"}, "base")
    ponta = _commit(repo, {"a.txt": "2\n"}, "ponta")
    monkeypatch.setattr(mod, "MAX_RELATORIO", 5)
    mod.gravar_ancora(base, ponta, "abcdçe")
    assert mod.ler_ancora(base, ponta) == "abcd"
    arquivo = mod._arquivo_ancora(base, ponta)
    dados = json.loads(arquivo.read_text(encoding="utf-8"))
    assert dados["base"] == base and dados["ponta"] == ponta and dados["quando"]
    assert list(arquivo.parent.glob("*.tmp")) == []


def test_intencao_commits_junta_blocos_e_corta_no_limite(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Blocos unidos por uma quebra; no limite exato não corta; corte UTF-8 limpo + (…)."""
    c1 = _commit(repo, {"a.txt": "1\n"}, "primeiro")
    c2 = _commit(repo, {"a.txt": "2\n"}, "segundo ççççç")
    texto = mod.intencao_commits([c1, c2])
    assert texto == f"== {c1[:7]} ==\nprimeiro\n== {c2[:7]} ==\nsegundo ççççç"
    tamanho = len(texto.encode("utf-8"))
    monkeypatch.setattr(mod, "MAX_INTENCAO", tamanho)
    assert mod.intencao_commits([c1, c2]) == texto
    monkeypatch.setattr(mod, "MAX_INTENCAO", tamanho - 2)
    assert mod.intencao_commits([c1, c2]) == texto[:-4] + "(…)"


def test_linhas_alteradas_copia_com_mudanca_usa_o_nome_do_mais(repo: Path) -> None:
    """Com diff.renames=copies não há `rename to`: o nome da cópia vem da linha +++."""
    texto = "".join(f"m{i}\n" for i in range(1, 11))
    base = _commit(repo, {"m.txt": texto}, "base")
    _git(repo, "config", "diff.renames", "copies")
    ponta = _commit(repo, {"m.txt": texto.replace("m1\n", "M1\n"),
                           "c b/m.txt": texto.replace("m5\n", "M5\n")}, "cópia")
    assert mod.linhas_alteradas(base, ponta) == "c b/m.txt: 5\nm.txt: 1"
