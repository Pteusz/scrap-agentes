"""Transcrição de vídeo ou áudio em trechos com minutagem. Independe de qualquer rede social.

Entra um arquivo; sai uma lista ordenada de {inicio_s, fim_s, texto} (vazia se não houver fala).
Usa faster-whisper em CPU com int8 e VAD ligado. Um trabalho por vez (trava no processo e entre
processos). Configuração por ambiente: SCRAPAGENTES_WHISPER_MODELO (padrão `small`),
SCRAPAGENTES_IDIOMA (padrão `pt`), SCRAPAGENTES_WHISPER_BEAM (padrão 5; 1 é a busca gulosa,
bem mais rápida e um pouco menos precisa), SCRAPAGENTES_WHISPER_PARTES (padrão 1; com N>1 o áudio é
cortado em N partes nos pontos mais silenciosos e as partes são transcritas ao mesmo tempo, cada
uma com seu modelo) e SCRAPAGENTES_WHISPER_THREADS (CPU por parte; padrão 4 dividido pelas partes).
Mais partes gastam mais memória: um modelo carregado por parte. Ver docs/decisoes.md.

Uso: python -m scrapagentes.transcricao <arquivo> [--modelo small] [--referencia texto.txt]
Com --referencia imprime também o WER e o tempo de processamento sobre a duração do áudio.
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from pathlib import Path

from scrapagentes import midia

MODELO_PADRAO = "small"
IDIOMA_PADRAO = "pt"
BEAM_PADRAO = 5
PARTES_PADRAO = 1
THREADS_TOTAL = 4
MIN_PARTE_S = 10.0   # parte menor que isso não compensa o custo de carregar outro modelo
TAXA = 16000         # amostras por segundo do WAV extraído

_trava_processo = threading.Lock()
_modelos: dict[str, object] = {}
_modelos_partes: dict[tuple, list] = {}


class ErroTranscricao(Exception):
    pass


class TravaDeTrabalho:
    """Um trabalho pesado por vez: trava entre threads e, onde houver `fcntl`, entre processos."""

    def __init__(self, caminho: Path | None = None):
        self._caminho = caminho or Path(tempfile.gettempdir()) / "scrapagentes-transcricao.lock"
        self._arquivo = None

    def __enter__(self):
        _trava_processo.acquire()
        try:
            import fcntl

            self._arquivo = open(self._caminho, "a")
            fcntl.flock(self._arquivo, fcntl.LOCK_EX)
        except ImportError:  # sem fcntl (Windows): fica só a trava do processo
            self._arquivo = None
        except BaseException:
            _trava_processo.release()
            raise
        return self

    def __exit__(self, *exc):
        try:
            if self._arquivo is not None:
                self._arquivo.close()  # fechar libera o flock
        finally:
            _trava_processo.release()


def extrair_audio(arquivo: Path, destino: Path, ffmpeg: str | None = None) -> Path:
    """WAV 16 kHz, mono. Vídeo sem faixa de áudio vira erro claro, não trecho vazio."""
    proc = subprocess.run(
        [midia.localizar_ffmpeg(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
         "-i", str(arquivo), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(destino)],
        capture_output=True, text=True, timeout=600,
    )
    if proc.returncode != 0 or not destino.exists() or destino.stat().st_size <= 44:
        raise ErroTranscricao(f"não foi possível extrair áudio: {proc.stderr.strip()[-200:] or 'sem faixa de áudio'}")
    return destino


def normalizar_trechos(brutos, duracao_s: float | None) -> list[dict]:
    """Ordena, descarta vazios, corta no fim da duração e remove sobreposição."""
    trechos = []
    for ini, fim, texto in sorted(brutos, key=lambda t: (t[0], t[1])):
        texto = " ".join((texto or "").split())
        if not texto:
            continue
        ini = max(0.0, float(ini))
        fim = float(fim)
        if duracao_s is not None:
            ini, fim = min(ini, duracao_s), min(fim, duracao_s)
        if trechos:
            ini = max(ini, trechos[-1]["fim_s"])
        if fim <= ini:
            continue
        trechos.append({"inicio_s": round(ini, 2), "fim_s": round(fim, 2), "texto": texto})
    return trechos


def _ler_wav(caminho: Path):
    """WAV 16 kHz mono -> float32 em [-1, 1]. Evita depender do decodificador interno do faster-whisper."""
    import wave

    import numpy as np

    with wave.open(str(caminho), "rb") as w:
        if (w.getnchannels(), w.getframerate(), w.getsampwidth()) != (1, 16000, 2):
            raise ErroTranscricao("o áudio extraído não está em 16 kHz mono de 16 bits")
        bruto = w.readframes(w.getnframes())
    return np.frombuffer(bruto, dtype=np.int16).astype(np.float32) / 32768.0


def _carregar_modelo(nome: str):
    if nome not in _modelos:
        from faster_whisper import WhisperModel

        _modelos[nome] = WhisperModel(nome, device="cpu", compute_type="int8", cpu_threads=4)
    return _modelos[nome]


def _inteiro_do_ambiente(nome: str, padrao: int | None) -> int | None:
    bruto = os.environ.get(nome, "").strip()
    if not bruto:
        return padrao
    try:
        valor = int(bruto)
    except ValueError:
        valor = 0
    if valor < 1:
        raise ErroTranscricao(f"{nome} deve ser um inteiro maior ou igual a 1")
    return valor


def _beam() -> int:
    return _inteiro_do_ambiente("SCRAPAGENTES_WHISPER_BEAM", BEAM_PADRAO)


def _carregar_modelos_partes(nome: str, partes: int, threads: int) -> list:
    """Um modelo por parte (um modelo não roda duas transcrições ao mesmo tempo), guardados para reuso."""
    chave = (nome, partes, threads)
    if chave not in _modelos_partes:
        from faster_whisper import WhisperModel

        _modelos_partes[chave] = [
            WhisperModel(nome, device="cpu", compute_type="int8", cpu_threads=threads)
            for _ in range(partes)
        ]
    return _modelos_partes[chave]


def cortes(audio, partes: int) -> list[int]:
    """Índices de corte (com 0 e o fim) em `partes` pedaços. Cada corte cai na janela de 50 ms de menor
    energia até 3 s da divisão igual, para não partir uma palavra ao meio."""
    import numpy as np

    n = len(audio)
    pontos = [0]
    passo = TAXA // 20
    for i in range(1, partes):
        alvo = n * i // partes
        a = max(alvo - 3 * TAXA, pontos[-1] + TAXA)
        b = min(alvo + 3 * TAXA, n - TAXA)
        melhor = alvo
        if b - a >= passo:
            janelas = (b - a) // passo
            energia = np.sqrt(np.mean(audio[a:a + janelas * passo].reshape(janelas, passo) ** 2, axis=1))
            melhor = a + int(np.argmin(energia)) * passo
        pontos.append(melhor)
    return pontos + [n]


def _transcrever_em_partes(modelos: list, audio, idioma: str, beam: int) -> list[tuple]:
    pontos = cortes(audio, len(modelos))
    saidas: list = [None] * len(modelos)
    erros: list = []

    def trabalho(i: int):
        try:
            segmentos, _ = modelos[i].transcribe(
                audio[pontos[i]:pontos[i + 1]], language=idioma, vad_filter=True, temperature=0.0,
                condition_on_previous_text=False, beam_size=beam,
            )
            deslocamento = pontos[i] / TAXA
            saidas[i] = [(s.start + deslocamento, s.end + deslocamento, s.text) for s in segmentos]
        except BaseException as exc:  # a thread não propaga; quem chamou levanta
            erros.append(exc)

    threads = [threading.Thread(target=trabalho, args=(i,)) for i in range(len(modelos))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if erros:
        raise ErroTranscricao(f"falha ao transcrever em partes: {erros[0]}") from erros[0]
    return [b for parte in saidas for b in parte]


def transcrever(arquivo: Path, modelo: str | None = None, idioma: str | None = None,
                ffmpeg: str | None = None) -> list[dict]:
    arquivo = Path(arquivo)
    if not arquivo.is_file():
        raise ErroTranscricao(f"arquivo não encontrado: {arquivo.name}")
    modelo = modelo or os.environ.get("SCRAPAGENTES_WHISPER_MODELO", MODELO_PADRAO)
    idioma = idioma or os.environ.get("SCRAPAGENTES_IDIOMA", IDIOMA_PADRAO)
    beam = _beam()
    partes = _inteiro_do_ambiente("SCRAPAGENTES_WHISPER_PARTES", PARTES_PADRAO)
    threads = _inteiro_do_ambiente("SCRAPAGENTES_WHISPER_THREADS", max(1, THREADS_TOTAL // partes))
    with TravaDeTrabalho():
        with tempfile.TemporaryDirectory(prefix="scrapagentes-audio-") as pasta:
            wav = extrair_audio(arquivo, Path(pasta) / "audio.wav", ffmpeg)
            duracao = midia.duracao_video(wav, ffmpeg)
            audio = _ler_wav(wav)
            partes = min(partes, int((len(audio) / TAXA) // MIN_PARTE_S))
            if partes > 1:
                brutos = _transcrever_em_partes(_carregar_modelos_partes(modelo, partes, threads),
                                                audio, idioma, beam)
            else:
                segmentos, _ = _carregar_modelo(modelo).transcribe(
                    audio, language=idioma, vad_filter=True, temperature=0.0,
                    condition_on_previous_text=False, beam_size=beam,
                )
                brutos = [(s.start, s.end, s.text) for s in segmentos]
    return normalizar_trechos(brutos, duracao)


# ---------- avaliação ----------

def _palavras(texto: str) -> list[str]:
    texto = unicodedata.normalize("NFKC", texto).lower()
    texto = re.sub(r"[^\w\s]", " ", texto)
    return texto.split()


def wer(referencia: str, hipotese: str) -> float:
    """Taxa de erro de palavras (distância de edição sobre palavras / palavras da referência).
    Ignora maiúsculas e pontuação; acentos e algarismos contam como diferença."""
    ref, hip = _palavras(referencia), _palavras(hipotese)
    if not ref:
        raise ValueError("referência vazia")
    anterior = list(range(len(hip) + 1))
    for i, r in enumerate(ref, start=1):
        atual = [i]
        for j, h in enumerate(hip, start=1):
            atual.append(min(anterior[j] + 1, atual[j - 1] + 1, anterior[j - 1] + (r != h)))
        anterior = atual
    return anterior[-1] / len(ref)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m scrapagentes.transcricao")
    p.add_argument("arquivo", type=Path)
    p.add_argument("--modelo", default=None)
    p.add_argument("--idioma", default=None)
    p.add_argument("--referencia", type=Path, default=None, help="texto correto, para calcular o WER")
    args = p.parse_args(argv)
    try:
        t0 = time.monotonic()
        trechos = transcrever(args.arquivo, args.modelo, args.idioma)
        gasto = time.monotonic() - t0
    except ErroTranscricao as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    for t in trechos:
        print(f"[{t['inicio_s']:7.2f} -> {t['fim_s']:7.2f}] {t['texto']}")
    duracao = midia.duracao_video(args.arquivo)
    modelo = args.modelo or os.environ.get("SCRAPAGENTES_WHISPER_MODELO", MODELO_PADRAO)
    print(f"\nmodelo={modelo} trechos={len(trechos)} tempo={gasto:.1f}s duracao={duracao and round(duracao, 1)}s"
          + (f" tempo/duracao={gasto / duracao:.2f}x" if duracao else ""))
    if args.referencia:
        texto = " ".join(t["texto"] for t in trechos)
        print(f"WER={wer(args.referencia.read_text(encoding='utf-8'), texto):.1%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
