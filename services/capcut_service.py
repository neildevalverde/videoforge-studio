import os
import tempfile
import time
from typing import List, Dict, Callable, Optional
from engine.ffmpeg_wrapper import FFmpegWrapper
from engine.jobs import VideoJob, JobType, JobStatus
from engine.pipeline import JobQueue
from services.render_service import RenderService

def format_srt_time(seconds: float) -> str:
    """Converte segundos em formato de tempo SRT (HH:MM:SS,mmm)."""
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    msecs = int((seconds - int(seconds)) * 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{msecs:03d}"

def write_srt_file(segments: List[Dict], filepath: str):
    """Escreve uma lista de dicionários de legenda em formato SRT."""
    with open(filepath, "w", encoding="utf-8") as f:
        for idx, seg in enumerate(segments):
            f.write(f"{idx+1}\n")
            f.write(f"{format_srt_time(seg['start'])} --> {format_srt_time(seg['end'])}\n")
            f.write(f"{seg['text']}\n\n")

class AutoCapCutPipeline:
    """
    Pipeline Automático estilo CapCut.
    Dado um vídeo de entrada:
    1. Extrai áudio.
    2. Transcreve automaticamente (via mockup inteligente de Whisper).
    3. Ajusta o formato para vertical (TikTok/Reels 9:16) com redimensionamento.
    4. Queima as legendas sincronizadas (SRT) diretamente no vídeo final via FFmpeg.
    """

    def __init__(self, wrapper: FFmpegWrapper, queue: JobQueue, render_service: RenderService):
        self.wrapper = wrapper
        self.queue = queue
        self.render_service = render_service

    def generate_srt_for_video(self, video_path: str) -> List[Dict]:
        """Gera segmentos de legendas de exemplo cronometrados (mockup)."""
        try:
            meta = self.wrapper.get_video_metadata(video_path)
            duration = meta["duration"]
        except Exception:
            duration = 10.0

        # Cria legendas cronometradas divididas a cada 3 segundos
        segments = []
        texts = [
            "Bem-vindo ao processamento automático!",
            "Esta legenda foi gerada pelo pipeline estilo CapCut.",
            "Tudo está rodando de forma assíncrona com FFmpeg.",
            "Alta performance e aceleração de GPU integrados.",
            "VideoForge Studio Pro: Pronto para produção."
        ]
        
        step = 3.0
        current = 0.5
        text_idx = 0
        
        while current < duration:
            end = min(current + step - 0.5, duration)
            text = texts[text_idx % len(texts)]
            segments.append({
                "start": current,
                "end": end,
                "text": text
            })
            current += step
            text_idx += 1

        return segments

    def run_capcut_job(self, job: VideoJob, prog_cb: Callable[[float], None], cancel_cb: Callable[[], bool]) -> bool:
        """
        Executa as etapas do CapCut Automático encadeadas de forma nativa e otimizada.
        """
        video_path = job.inputs[0]
        output_path = job.output
        params = job.params
        
        prog_cb(5.0) # Inicia
        
        temp_dir = tempfile.gettempdir()
        srt_path = os.path.join(temp_dir, f"vfs_capcut_{job.id}.srt")
        
        # 1. Transcrição e Geração do arquivo SRT
        prog_cb(10.0)
        job.update_progress(15.0)
        segments = self.generate_srt_for_video(video_path)
        write_srt_file(segments, srt_path)
        
        # 2. Configura redimensionamento vertical e filtros de queima de legenda
        try:
            meta = self.wrapper.get_video_metadata(video_path)
            fw, fh = meta["width"], meta["height"]
        except Exception:
            fw, fh = 1280, 720
            
        target_w, target_h = 1080, 1920 # TikTok vertical 9:16
        
        # Ajusta dimensões de escala mantendo o aspect ratio (fit com barras pretas)
        scale = min(target_w / fw, target_h / fh)
        nw, nh = int(fw * scale), int(fh * scale)
        if nw % 2 != 0: nw -= 1
        if nh % 2 != 0: nh -= 1
        ox = (target_w - nw) // 2
        oy = (target_h - nh) // 2

        # Escapa o caminho do arquivo SRT para funcionamento no FFmpeg do Windows
        escaped_srt = srt_path.replace("\\", "/").replace(":", "\\:")
        
        # Construção da linha de comando
        codec = params.get("codec", "libx264")
        crf = params.get("crf", 18)
        preset_speed = params.get("preset_speed", "ultrafast")
        
        # Filtros: 
        # 1. Cria canvas preto do tamanho alvo (1080x1920)
        # 2. Redimensiona o vídeo original e sobrepõe no centro
        # 3. Aplica o filtro de queima de legenda SRT
        filter_complex = (
            f"[0:v]scale={nw}:{nh}[scaled_vid];"
            f"color=c=black:s={target_w}x{target_h}:d=1[bg];"
            f"[bg][scaled_vid]overlay={ox}:{oy}:shortest=1[merged];"
            f"[merged]subtitles='{escaped_srt}':force_style='FontSize=16,PrimaryColour=&H00FFFF,OutlineColour=&H000000,BorderStyle=1,Outline=2'[outv]"
        )

        cmd = [
            self.wrapper.ffmpeg_path, "-y",
            "-i", video_path,
            "-filter_complex", filter_complex,
            "-map", "[outv]",
            "-map", "0:a:0?", # Mapeia o áudio original do vídeo
            "-shortest"
        ]

        if codec == "h264_nvenc" and "h264_nvenc" in self.wrapper.gpu_encoders:
            cmd += ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "constqp", "-qp", str(crf)]
        else:
            cmd += ["-c:v", "libx264", "-preset", preset_speed, "-crf", str(crf)]

        cmd += ["-c:a", "aac", "-b:a", "192k", output_path]

        # Executa comando final do FFmpeg
        success = self.wrapper.execute(cmd, total_duration=meta.get("duration", 10.0), progress_callback=prog_cb, cancel_check=cancel_cb)

        # Remove arquivo SRT temporário
        try:
            if os.path.exists(srt_path):
                os.remove(srt_path)
        except Exception:
            pass

        return success
