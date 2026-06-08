import os
import re
import sys
import json
import subprocess
import time
from typing import Callable, List, Optional, Tuple, Dict

class FFmpegWrapper:
    """
    Wrapper para execução de comandos FFmpeg e FFprobe com suporte a
    parsing de progresso em tempo real e detecção de GPU.
    """

    def __init__(self, ffmpeg_path: str = "ffmpeg", ffprobe_path: str = "ffprobe"):
        self.ffmpeg_path = ffmpeg_path
        self.ffprobe_path = ffprobe_path
        self.gpu_encoders = self.detect_gpu_support()

    def detect_gpu_support(self) -> List[str]:
        """
        Detecta codificadores de GPU suportados pelo FFmpeg instalado.
        Retorna uma lista de strings contendo os encoders de GPU disponíveis (ex: 'h264_nvenc', 'h264_qsv').
        """
        gpu_encoders = []
        cflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        try:
            # Executa ffmpeg -encoders para listar encoders
            proc = subprocess.run(
                [self.ffmpeg_path, "-encoders"],
                capture_output=True,
                text=True,
                creationflags=cflags,
                errors='ignore'
            )
            output = proc.stdout
            
            # Padrões comuns de encoders de hardware
            targets = {
                "h264_nvenc": "NVIDIA NVENC",
                "hevc_nvenc": "NVIDIA HEVC NVENC",
                "h264_qsv": "Intel Quick Sync Video",
                "h264_amf": "AMD Advanced Media Framework",
                "h264_videotoolbox": "Apple VideoToolbox"
            }
            
            for encoder in targets:
                if encoder in output:
                    gpu_encoders.append(encoder)
        except Exception:
            # Silencia erros se o ffmpeg não estiver no path ou der erro
            pass
        return gpu_encoders

    def check_install(self) -> Tuple[bool, str]:
        """
        Verifica se o FFmpeg e FFprobe estão instalados e disponíveis.
        Retorna (True, 'versão') ou (False, mensagem de erro/guia).
        """
        cflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        try:
            proc = subprocess.run(
                [self.ffmpeg_path, "-version"],
                capture_output=True,
                text=True,
                creationflags=cflags,
                errors='ignore'
            )
            if proc.returncode == 0:
                first_line = proc.stdout.splitlines()[0]
                return True, first_line
        except Exception:
            pass

        instructions = (
            "FFmpeg não foi detectado no sistema.\n\n"
            "Instruções para instalação:\n"
            "Windows:\n"
            "  Execute o seguinte comando no PowerShell como Administrador:\n"
            "  winget install ffmpeg\n\n"
            "macOS:\n"
            "  Execute usando Homebrew:\n"
            "  brew install ffmpeg\n\n"
            "Linux (Ubuntu/Debian):\n"
            "  sudo apt-get update && sudo apt-get install ffmpeg\n\n"
            "Após instalar, reinicie a aplicação."
        )
        return False, instructions

    def get_video_metadata(self, video_path: str) -> Dict:
        """
        Extrai metadados do vídeo usando o FFprobe.
        Retorna um dicionário com: width, height, fps, duration, nb_frames.
        """
        cflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        if not os.path.exists(video_path):
            raise FileNotFoundError(f"Arquivo não encontrado: {video_path}")

        cmd = [
            self.ffprobe_path,
            "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height,r_frame_rate,duration,nb_frames",
            "-of", "json",
            video_path
        ]

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                creationflags=cflags,
                errors='ignore'
            )
            data = json.loads(proc.stdout)
            if "streams" in data and len(data["streams"]) > 0:
                stream = data["streams"][0]
                
                # Resolução
                width = int(stream.get("width", 0))
                height = int(stream.get("height", 0))
                
                # FPS
                fps_str = stream.get("r_frame_rate", "30/1")
                if "/" in fps_str:
                    num, den = fps_str.split("/")
                    fps = float(num) / float(den) if float(den) > 0 else 30.0
                else:
                    fps = float(fps_str)
                
                # Duração
                duration = float(stream.get("duration", 0.0))
                
                # Quadros totais
                nb_frames_str = stream.get("nb_frames")
                if nb_frames_str and nb_frames_str.isdigit():
                    nb_frames = int(nb_frames_str)
                else:
                    # Estima nb_frames se ausente
                    nb_frames = int(duration * fps) if duration > 0 else 0

                return {
                    "width": width,
                    "height": height,
                    "fps": fps,
                    "duration": duration,
                    "nb_frames": nb_frames
                }
        except Exception as e:
            # Fallback se o FFprobe falhar (usando OpenCV como alternativa secundária)
            try:
                import cv2
                cap = cv2.VideoCapture(video_path)
                if cap.isOpened():
                    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
                    nb_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
                    duration = nb_frames / fps if fps > 0 else 0.0
                    cap.release()
                    return {
                        "width": w,
                        "height": h,
                        "fps": fps,
                        "duration": duration,
                        "nb_frames": nb_frames
                    }
            except Exception:
                pass
            raise RuntimeError(f"Falha ao ler metadados do vídeo {video_path}: {e}")

        raise RuntimeError(f"Nenhum stream de vídeo encontrado em {video_path}")

    def execute(self, cmd: List[str], total_duration: float = 0.0,
                progress_callback: Optional[Callable[[float], None]] = None,
                cancel_check: Optional[Callable[[], bool]] = None) -> bool:
        """
        Executa um comando FFmpeg, capturando a saída de progresso (-progress pipe:1)
        e atualizando o callback de progresso (0.0 a 100.0).
        Suporta cancelamento cooperativo via cancel_check().
        """
        cflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        
        # Garante que o progresso seja impresso no stdout para que possamos ler
        # Inserimos os parâmetros de progresso antes do arquivo de saída (último argumento)
        cmd_with_progress = cmd[:-1] + ["-progress", "pipe:1", "-nostats"] + [cmd[-1]]
        
        try:
            proc = subprocess.Popen(
                cmd_with_progress,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
                creationflags=cflags,
                errors='ignore'
            )
            
            # Dicionário para guardar dados de progresso lidos do stdout
            prog_data = {}
            
            while proc.poll() is None:
                # Verifica se houve pedido de cancelamento externo
                if cancel_check and cancel_check():
                    proc.terminate()
                    proc.wait()
                    return False
                
                # Lê a saída de progresso linha a linha
                line = proc.stdout.readline()
                if not line:
                    time.sleep(0.05)
                    continue
                
                line = line.strip()
                if "=" in line:
                    key, val = line.split("=", 1)
                    prog_data[key.strip()] = val.strip()
                
                # Se completou uma iteração do relatório do FFmpeg
                if "progress" in prog_data:
                    # Calcula progresso com base na duração (mais confiável)
                    out_time_us = prog_data.get("out_time_us")
                    if out_time_us and out_time_us.isdigit() and total_duration > 0:
                        current_secs = float(out_time_us) / 1000000.0
                        pct = min(100.0, (current_secs / total_duration) * 100.0)
                        if progress_callback:
                            progress_callback(pct)
                    
                    if prog_data["progress"] == "end":
                        break
                        
                    prog_data.clear()
            
            # Aguarda encerramento oficial
            proc.wait()
            if proc.stdout:
                proc.stdout.close()
            
            # Retorna True se o processo terminou com sucesso (código 0)
            return proc.returncode == 0
        except Exception as e:
            print(f"Erro ao executar FFmpeg: {e}", file=sys.stderr)
            return False

    # ──── OPERAÇÕES DA ENGINE ────

    def trim(self, input_path: str, output_path: str, start: float, duration: float,
             progress_callback: Optional[Callable[[float], None]] = None,
             cancel_check: Optional[Callable[[], bool]] = None,
             reencode: bool = True) -> bool:
        """
        Corta um segmento do vídeo.
        Re-encoda por padrão para garantir precisão de quadros (frame accuracy).
        """
        if reencode:
            cmd = [
                self.ffmpeg_path, "-y",
                "-ss", str(start),
                "-t", str(duration),
                "-i", input_path,
                "-c:v", "libx264", "-preset", "fast", "-crf", "18",
                "-c:a", "aac", "-b:a", "192k",
                output_path
            ]
        else:
            # Sem re-encodificação (super rápido, mas pode falhar a precisão de keyframes)
            cmd = [
                self.ffmpeg_path, "-y",
                "-ss", str(start),
                "-t", str(duration),
                "-i", input_path,
                "-c", "copy",
                output_path
            ]
        
        return self.execute(cmd, total_duration=duration, progress_callback=progress_callback, cancel_check=cancel_check)

    def concat(self, input_paths: List[str], output_path: str,
               progress_callback: Optional[Callable[[float], None]] = None,
               cancel_check: Optional[Callable[[], bool]] = None) -> bool:
        """
        Concatena vários vídeos usando o Concat Demuxer do FFmpeg (rápido, sem re-encodificar).
        Ideal para clipes com mesmos codecs e resoluções.
        """
        if not input_paths:
            return False

        # Calcula a duração total estimada somando a duração de cada vídeo
        total_duration = 0.0
        for path in input_paths:
            try:
                meta = self.get_video_metadata(path)
                total_duration += meta["duration"]
            except Exception:
                pass

        # Cria arquivo temporário de lista para o demuxer
        import tempfile
        fd, list_path = tempfile.mkstemp(suffix=".txt", text=True)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                for path in input_paths:
                    # FFmpeg requer caminhos formatados corretamente (barra normal e escapados)
                    abs_path = os.path.abspath(path).replace('\\', '/')
                    f.write(f"file '{abs_path}'\n")

            cmd = [
                self.ffmpeg_path, "-y",
                "-f", "concat",
                "-safe", "0",
                "-i", list_path,
                "-c", "copy",
                output_path
            ]

            success = self.execute(cmd, total_duration=total_duration, progress_callback=progress_callback, cancel_check=cancel_check)
        finally:
            try:
                os.remove(list_path)
            except Exception:
                pass

        return success

    def add_audio(self, video_path: str, audio_path: str, output_path: str,
                  progress_callback: Optional[Callable[[float], None]] = None,
                  cancel_check: Optional[Callable[[], bool]] = None,
                  mix: bool = False) -> bool:
        """
        Mescla um arquivo de áudio com um vídeo.
        Se 'mix' for False, substitui o áudio existente. Se for True, mistura os dois áudios.
        """
        meta = self.get_video_metadata(video_path)
        total_duration = meta["duration"]

        if mix:
            cmd = [
                self.ffmpeg_path, "-y",
                "-i", video_path,
                "-i", audio_path,
                "-filter_complex", "[0:a][1:a]amix=inputs=2:duration=first[aout]",
                "-map", "0:v",
                "-map", "[aout]",
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k",
                "-shortest",
                output_path
            ]
        else:
            cmd = [
                self.ffmpeg_path, "-y",
                "-i", video_path,
                "-i", audio_path,
                "-map", "0:v:0",
                "-map", "1:a:0",
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k",
                "-shortest",
                output_path
            ]

        return self.execute(cmd, total_duration=total_duration, progress_callback=progress_callback, cancel_check=cancel_check)

    def extract_audio(self, video_path: str, output_path: str,
                      progress_callback: Optional[Callable[[float], None]] = None,
                      cancel_check: Optional[Callable[[], bool]] = None) -> bool:
        """
        Extrai a faixa de áudio de um vídeo e a salva em MP3 (ou formato de escolha).
        """
        meta = self.get_video_metadata(video_path)
        total_duration = meta["duration"]

        # Determina codec baseado na extensão
        ext = os.path.splitext(output_path)[1].lower()
        if ext == ".mp3":
            codec_args = ["-c:a", "libmp3lame", "-q:a", "2"]
        elif ext == ".wav":
            codec_args = ["-c:a", "pcm_s16le"]
        else:
            codec_args = ["-c:a", "aac", "-b:a", "192k"]

        cmd = [
            self.ffmpeg_path, "-y",
            "-i", video_path,
            "-vn"
        ] + codec_args + [output_path]

        return self.execute(cmd, total_duration=total_duration, progress_callback=progress_callback, cancel_check=cancel_check)

    def compress(self, input_path: str, output_path: str, crf: int = 23,
                 preset: str = "medium", codec: str = "libx264",
                 target_bitrate_kbps: Optional[int] = None,
                 progress_callback: Optional[Callable[[float], None]] = None,
                 cancel_check: Optional[Callable[[], bool]] = None) -> bool:
        """
        Comprime o vídeo usando CRF (qualidade inteligente) ou Bitrate Alvo.
        Se target_bitrate_kbps for fornecido, executa compressão baseada em bitrate (single pass).
        """
        meta = self.get_video_metadata(input_path)
        total_duration = meta["duration"]

        cmd = [
            self.ffmpeg_path, "-y",
            "-i", input_path
        ]

        # Configurações de vídeo baseadas no Codec / Aceleração por Hardware
        if codec == "h264_nvenc":
            cmd += ["-c:v", "h264_nvenc", "-preset", "p4"] # P4 é o padrão balanceado do NVENC
            if target_bitrate_kbps:
                cmd += ["-b:v", f"{target_bitrate_kbps}k", "-maxrate", f"{int(target_bitrate_kbps*1.5)}k", "-bufsize", f"{target_bitrate_kbps*2}k"]
            else:
                # NVENC usa -cq para controle de qualidade constante equivalente a CRF
                cmd += ["-rc", "constqp", "-qp", str(crf)]
        else:
            # Padrão CPU libx264
            cmd += ["-c:v", "libx264", "-preset", preset]
            if target_bitrate_kbps:
                cmd += ["-b:v", f"{target_bitrate_kbps}k", "-maxrate", f"{int(target_bitrate_kbps*1.5)}k", "-bufsize", f"{target_bitrate_kbps*2}k"]
            else:
                cmd += ["-crf", str(crf)]

        # Áudio aac padrão
        cmd += ["-c:a", "aac", "-b:a", "192k", output_path]

        return self.execute(cmd, total_duration=total_duration, progress_callback=progress_callback, cancel_check=cancel_check)
