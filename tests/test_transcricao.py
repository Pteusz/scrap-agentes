"""Transcrição sem modelo: normalização, WER, extração de áudio e trava. O modelo real fica em tests_reais."""
import threading
import time

import pytest

from scrapagentes import transcricao
from scrapagentes.transcricao import ErroTranscricao, TravaDeTrabalho, normalizar_trechos, wer


def test_normaliza_ordena_corta_e_remove_sobreposicao():
    brutos = [(5.0, 8.0, " segundo "), (0.0, 5.5, "primeiro"), (9.0, 9.0, "vazio de tempo"),
              (8.0, 20.0, "terceiro"), (3.0, 4.0, "   ")]
    t = normalizar_trechos(brutos, duracao_s=12.0)
    assert [x["texto"] for x in t] == ["primeiro", "segundo", "terceiro"]
    assert t[0] == {"inicio_s": 0.0, "fim_s": 5.5, "texto": "primeiro"}
    assert t[1]["inicio_s"] == 5.5  # não sobrepõe o anterior
    assert t[-1]["fim_s"] == 12.0   # não passa da duração
    assert all(a["fim_s"] <= b["inicio_s"] for a, b in zip(t, t[1:]))


def test_sem_fala_devolve_lista_vazia():
    assert normalizar_trechos([], 10.0) == []
    assert normalizar_trechos([(1, 2, "  ")], 10.0) == []


def test_wer():
    assert wer("a casa é azul", "A casa é azul!") == 0
    assert wer("a casa é azul", "a casa azul") == pytest.approx(0.25)   # uma exclusão
    assert wer("um dois", "um tres quatro") == pytest.approx(1.0)       # 1 troca + 1 inserção
    with pytest.raises(ValueError):
        wer("", "x")


def test_extrair_audio_16k_mono(midias, tmp_path):
    wav = transcricao.extrair_audio(midias["video"], tmp_path / "a.wav")
    dados = wav.read_bytes()
    assert dados[:4] == b"RIFF" and dados[8:12] == b"WAVE"
    assert int.from_bytes(dados[22:24], "little") == 1       # mono
    assert int.from_bytes(dados[24:28], "little") == 16000   # 16 kHz


class _ModeloFalso:
    def __init__(self):
        self.beam = None

    def transcribe(self, audio, **opcoes):
        self.beam = opcoes["beam_size"]
        return iter([]), None


@pytest.mark.parametrize("valor, esperado", [(None, 5), ("1", 1), (" 3 ", 3)])
def test_beam_vem_do_ambiente_com_padrao_5(midias, monkeypatch, valor, esperado):
    falso = _ModeloFalso()
    monkeypatch.setitem(transcricao._modelos, "small", falso)
    monkeypatch.delenv("SCRAPAGENTES_WHISPER_BEAM", raising=False)
    if valor is not None:
        monkeypatch.setenv("SCRAPAGENTES_WHISPER_BEAM", valor)
    assert transcricao.transcrever(midias["video"], modelo="small") == []
    assert falso.beam == esperado


@pytest.mark.parametrize("valor", ["0", "-2", "rapido"])
def test_beam_invalido_vira_erro_claro(midias, monkeypatch, valor):
    monkeypatch.setitem(transcricao._modelos, "small", _ModeloFalso())
    monkeypatch.setenv("SCRAPAGENTES_WHISPER_BEAM", valor)
    with pytest.raises(ErroTranscricao, match="SCRAPAGENTES_WHISPER_BEAM"):
        transcricao.transcrever(midias["video"], modelo="small")


class _Seg:
    def __init__(self, ini, fim, texto):
        self.start, self.end, self.text = ini, fim, texto


class _ModeloPorParte:
    """Devolve um trecho por pedaço de áudio, com tempo relativo ao início do pedaço."""

    def __init__(self, texto):
        self.texto, self.tamanho = texto, None

    def transcribe(self, audio, **opcoes):
        self.tamanho = len(audio)
        return iter([_Seg(0.5, 1.5, self.texto)]), None


def _audio_com_silencios(segundos, silencios):
    import numpy as np

    audio = np.full(segundos * 16000, 0.3, dtype=np.float32)
    for s in silencios:
        audio[int(s * 16000):int((s + 0.2) * 16000)] = 0.0
    return audio


def test_cortes_caem_no_trecho_mais_silencioso():
    audio = _audio_com_silencios(60, [28.9, 44.1])
    pontos = transcricao.cortes(audio, 4)
    assert pontos[0] == 0 and pontos[-1] == len(audio) and len(pontos) == 5
    assert pontos == sorted(pontos)
    assert any(abs(p / 16000 - 28.9) < 0.3 for p in pontos)
    assert any(abs(p / 16000 - 44.1) < 0.3 for p in pontos)
    assert transcricao.cortes(audio, 1) == [0, len(audio)]


def test_partes_somam_deslocamento_e_mantem_ordem():
    audio = _audio_com_silencios(40, [])
    modelos = [_ModeloPorParte(f"parte{i}") for i in range(4)]
    brutos = transcricao._transcrever_em_partes(modelos, audio, "pt", 1)
    pontos = transcricao.cortes(audio, 4)
    assert [b[2] for b in brutos] == ["parte0", "parte1", "parte2", "parte3"]
    assert [round(b[0], 3) for b in brutos] == [round(0.5 + p / 16000, 3) for p in pontos[:-1]]
    assert sum(m.tamanho for m in modelos) == len(audio)


def test_falha_numa_parte_vira_erro_de_transcricao():
    class Quebra:
        def transcribe(self, audio, **opcoes):
            raise RuntimeError("sem memória")

    with pytest.raises(ErroTranscricao, match="sem memória"):
        transcricao._transcrever_em_partes([_ModeloPorParte("a"), Quebra()], _audio_com_silencios(30, []), "pt", 1)


def test_partes_do_ambiente_usam_um_modelo_por_parte(midias, monkeypatch):
    monkeypatch.setattr(transcricao, "_ler_wav", lambda _: _audio_com_silencios(45, []))
    monkeypatch.setattr(transcricao.midia, "duracao_video", lambda *a, **k: 45.0)
    chamadas = []

    def falso(nome, partes, threads):
        chamadas.append((nome, partes, threads))
        return [_ModeloPorParte(f"p{i}") for i in range(partes)]

    monkeypatch.setattr(transcricao, "_carregar_modelos_partes", falso)
    monkeypatch.setenv("SCRAPAGENTES_WHISPER_PARTES", "4")
    monkeypatch.delenv("SCRAPAGENTES_WHISPER_THREADS", raising=False)
    trechos = transcricao.transcrever(midias["video"], modelo="small")
    assert chamadas == [("small", 4, 1)]
    assert [t["texto"] for t in trechos] == ["p0", "p1", "p2", "p3"]
    assert all(a["fim_s"] <= b["inicio_s"] for a, b in zip(trechos, trechos[1:]))


def test_audio_curto_nao_se_divide(midias, monkeypatch):
    falso = _ModeloFalso()
    monkeypatch.setitem(transcricao._modelos, "small", falso)
    monkeypatch.setattr(transcricao, "_ler_wav", lambda _: _audio_com_silencios(15, []))
    monkeypatch.setenv("SCRAPAGENTES_WHISPER_PARTES", "4")
    transcricao.transcrever(midias["video"], modelo="small")
    assert falso.beam == 5   # caiu no caminho de uma passada só


@pytest.mark.parametrize("nome, valor", [("SCRAPAGENTES_WHISPER_PARTES", "0"),
                                         ("SCRAPAGENTES_WHISPER_PARTES", "muitas"),
                                         ("SCRAPAGENTES_WHISPER_THREADS", "-1")])
def test_partes_e_threads_invalidos(midias, monkeypatch, nome, valor):
    monkeypatch.setenv(nome, valor)
    with pytest.raises(ErroTranscricao, match=nome):
        transcricao.transcrever(midias["video"], modelo="small")


def test_arquivo_inexistente_ou_sem_audio(tmp_path):
    with pytest.raises(ErroTranscricao):
        transcricao.transcrever(tmp_path / "nao_existe.mp4")
    vazio = tmp_path / "lixo.mp4"
    vazio.write_bytes(b"isto nao e um video")
    with pytest.raises(ErroTranscricao):
        transcricao.extrair_audio(vazio, tmp_path / "a.wav")


def test_um_trabalho_por_vez(tmp_path):
    ativos, pico = [0], [0]
    controle = threading.Lock()

    def trabalho():
        with TravaDeTrabalho(tmp_path / "t.lock"):
            with controle:
                ativos[0] += 1
                pico[0] = max(pico[0], ativos[0])
            time.sleep(0.15)
            with controle:
                ativos[0] -= 1

    ths = [threading.Thread(target=trabalho) for _ in range(4)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert pico[0] == 1


def test_trava_entre_processos(tmp_path):
    fcntl = pytest.importorskip("fcntl")
    import subprocess
    import sys
    lock = tmp_path / "p.lock"
    codigo = (
        "import sys,time;from pathlib import Path;"
        "from scrapagentes.transcricao import TravaDeTrabalho;"
        "t=TravaDeTrabalho(Path(sys.argv[1]));t.__enter__();print('preso',flush=True);time.sleep(1.5)"
    )
    filho = subprocess.Popen([sys.executable, "-c", codigo, str(lock)], stdout=subprocess.PIPE, text=True)
    assert filho.stdout.readline().strip() == "preso"
    t0 = time.monotonic()
    with TravaDeTrabalho(lock):
        esperou = time.monotonic() - t0
    filho.wait()
    assert esperou >= 0.8
