import os
import tempfile
import textwrap
from typing import Dict, Any, List, Optional, Tuple, Callable
from PIL import Image, ImageDraw, ImageFont
import cv2
import numpy as np

from engine.jobs import VideoJob, JobStatus
from engine.ffmpeg_wrapper import FFmpegWrapper

class SubtitleService:
    """
    Serviço estruturado para transcrição e geração de legendas automáticas.
    Deixa o hook preparado para integração futura com Whisper ou outra API de IA.
    """

    def __init__(self):
        pass

    def transcribe_video(self, video_path: str, progress_callback: Optional[Callable[[float], None]] = None) -> str:
        """
        Estrutura pronta para transcrição.
        Para integrar o Whisper local no futuro:
            import whisper
            model = whisper.load_model("base")
            result = model.transcribe(video_path)
            return result["text"]
        """
        # Mock de progresso e transcrição fictícia baseada no nome do vídeo
        if progress_callback:
            progress_callback(10.0)
            time_sleep = 0.1
            for p in range(20, 101, 20):
                import time
                time.sleep(time_sleep)
                progress_callback(float(p))
        
        filename = os.path.basename(video_path)
        name_no_ext = os.path.splitext(filename)[0]
        
        # Gera uma legenda fictícia amigável
        return f"Esta é uma legenda automática simulada para o vídeo {name_no_ext}. Substitua esta integração pelo Whisper SDK."


class RenderService:
    """
    Serviço de alta legibilidade que orquestra a renderização e aplicação de presets,
    resoluções, imagens sobrepostas e legendas manuais.
    """

    def __init__(self, wrapper: FFmpegWrapper):
        self.wrapper = wrapper
        self.subtitle_service = SubtitleService()

    def run_montage_job(self, job: VideoJob, prog_cb: Callable[[float], None], cancel_cb: Callable[[], bool]) -> bool:
        """
        Executor de job para o tipo MONTAGE.
        Gera os frames estáticos necessários, monta a linha de comando com filtros complexos
        do FFmpeg e executa a renderização.
        """
        video_path = job.inputs[0]
        output_path = job.output
        params = job.params

        if not os.path.exists(video_path):
            return False

        # 1. Carrega metadados do vídeo original
        try:
            meta = self.wrapper.get_video_metadata(video_path)
            fw, fh = meta["width"], meta["height"]
        except Exception as e:
            print(f"Erro ao extrair metadados para o job {job.id}: {e}")
            return False

        # 2. Configura o Preset de Resolução e Aspect Ratio
        preset = params.get("preset", "Custom") # YouTube, TikTok, Reels, Custom
        bg_use = params.get("bg_use", True)
        bg_path = params.get("bg_path", "")

        # Resolução padrão do output final dependendo do Preset
        if preset in ("TikTok", "Instagram Reels"):
            target_w, target_h = 1080, 1920
        elif preset == "YouTube":
            target_w, target_h = 1920, 1080
        else: # Custom
            # Tenta usar a resolução do background se disponível, senão a original
            if bg_use and bg_path and os.path.exists(bg_path):
                try:
                    bg_img = Image.open(bg_path)
                    target_w, target_h = bg_img.size
                except Exception:
                    target_w, target_h = fw, fh
            else:
                target_w, target_h = fw, fh

        # Garante que dimensões sejam pares para evitar problemas com h264
        if target_w % 2 != 0: target_w -= 1
        if target_h % 2 != 0: target_h -= 1

        # 3. Calcula o dimensionamento e posicionamento do vídeo
        if bg_use and bg_path and os.path.exists(bg_path):
            # Obtém a área do vídeo definida pelo usuário
            video_area = params.get("video_area") # (x, y, w, h)
            if video_area:
                vx, vy, vw, vh = video_area
            else:
                # Fallback: tela cheia
                vx, vy, vw, vh = 0, 0, target_w, target_h
            
            # Ajusta proporções mantendo aspect ratio
            scale = min(vw / fw, vh / fh)
            nw, nh = int(fw * scale), int(fh * scale)
            ox = max(0, min(vx + (vw - nw) // 2, target_w - nw))
            oy = max(0, min(vy + (vh - nh) // 2, target_h - nh))
            nw = min(nw, target_w - ox)
            nh = min(nh, target_h - oy)
        else:
            # Caso sem background (Vídeo Direto)
            # Se for TikTok/Reels vertical e o vídeo for horizontal, faz fit com barras pretas
            if preset in ("TikTok", "Instagram Reels") and fw > fh:
                scale = min(target_w / fw, target_h / fh)
                nw, nh = int(fw * scale), int(fh * scale)
                ox = (target_w - nw) // 2
                oy = (target_h - nh) // 2
            else:
                target_w, target_h = fw, fh
                nw, nh = fw, fh
                ox, oy = 0, 0

        # Arredonda nw e nh para números pares
        if nw % 2 != 0: nw -= 1
        if nh % 2 != 0: nh -= 1

        # 4. Desenha as legendas via PIL em uma imagem transparente temporária
        subtitle_text = params.get("subtitle_text", "")
        bg_frame = None
        has_subtitle = False
        temp_dir = tempfile.gettempdir()
        sub_img_path = os.path.join(temp_dir, f"vfs_sub_{job.id}.png")

        if subtitle_text:
            sub_color = params.get("sub_color", "Branco")
            sub_outline = params.get("sub_outline", True)
            sub_size = params.get("sub_size", 40)
            sub_align = params.get("sub_align", "Centro")
            sub_font_name = params.get("sub_font", "Arial")
            sub_pos_pct = params.get("sub_pos", [0.5, 0.85])

            # Mapeamento simples de arquivos de fontes no Windows
            is_bold = "Bold" in sub_font_name
            clean_font_name = sub_font_name.replace(" Bold", "").strip()
            _font_map = {
                'Arial':           ('arialbd.ttf' if is_bold else 'arial.ttf'),
                'Impact':          'impact.ttf',
                'Verdana':         ('verdanab.ttf' if is_bold else 'verdana.ttf'),
                'Tahoma':          ('tahomabd.ttf' if is_bold else 'tahoma.ttf'),
                'Trebuchet MS':    ('trebucbd.ttf' if is_bold else 'trebuc.ttf'),
                'Georgia':         ('georgiab.ttf' if is_bold else 'georgia.ttf'),
                'Times New Roman': ('timesbd.ttf'  if is_bold else 'times.ttf'),
                'Courier New':     ('courbd.ttf'   if is_bold else 'cour.ttf'),
                'Comic Sans MS':   ('comicbd.ttf'  if is_bold else 'comic.ttf'),
                'Calibri':         ('calibrib.ttf' if is_bold else 'calibri.ttf'),
            }
            ttf_file = _font_map.get(clean_name := clean_font_name, 'arial.ttf')

            try:
                pil_font = ImageFont.truetype(ttf_file, sub_size)
            except Exception:
                try:
                    pil_font = ImageFont.truetype("arial.ttf", sub_size)
                except Exception:
                    pil_font = ImageFont.load_default()

            # Cria imagem transparente
            pil_img = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(pil_img)

            # Enrola texto
            avg_char_width = max(1, int(sub_size * 0.55))
            box_w = int(target_w * 0.9)
            max_chars = max(10, box_w // avg_char_width)
            wrapped_lines = [textwrap.fill(line, width=max_chars) for line in subtitle_text.splitlines()]
            wrapped_text = "\n".join(wrapped_lines)

            align_pil = "center"
            if sub_align == "Esquerda": align_pil = "left"
            elif sub_align == "Direita": align_pil = "right"

            main_color = (255, 255, 255, 255) if sub_color == "Branco" else (0, 0, 0, 255)
            outline_color = (0, 0, 0, 255) if sub_color == "Branco" else (255, 255, 255, 255)
            sub_outline_off = max(1, sub_size // 20)

            # Medição
            bbox = draw.multiline_textbbox((0, 0), wrapped_text, font=pil_font, align=align_pil)
            text_w = bbox[2] - bbox[0]
            text_h = bbox[3] - bbox[1]

            cx = int(sub_pos_pct[0] * target_w)
            cy = int(sub_pos_pct[1] * target_h)
            sub_x = cx - text_w // 2
            sub_y = cy - text_h // 2

            if sub_outline:
                off = sub_outline_off
                for dx in [-off, 0, off]:
                    for dy in [-off, 0, off]:
                        if dx != 0 or dy != 0:
                            draw.multiline_text((sub_x + dx, sub_y + dy), wrapped_text,
                                                font=pil_font, fill=outline_color, align=align_pil)

            draw.multiline_text((sub_x, sub_y), wrapped_text, font=pil_font, fill=main_color, align=align_pil)
            pil_img.save(sub_img_path, "PNG")
            has_subtitle = True

        # 5. Processa imagem sobreposta (Overlay)
        overlay_image_path = params.get("overlay_image_path", "")
        has_overlay_image = False
        ovl_img_path = os.path.join(temp_dir, f"vfs_ovl_{job.id}.png")
        ox_img = oy_img = 0

        if overlay_image_path and os.path.exists(overlay_image_path):
            overlay_pos = params.get("overlay_pos", [0.5, 0.5])
            overlay_scale = params.get("overlay_scale", 100)

            try:
                with Image.open(overlay_image_path) as pil_overlay:
                    orig_w, orig_h = pil_overlay.size
                    ref_h = 1080.0 if target_w >= target_h else 1920.0
                    scale_ratio = target_h / ref_h
                    ow = int(orig_w * (overlay_scale / 100.0) * scale_ratio)
                    oh = int(orig_h * (overlay_scale / 100.0) * scale_ratio)
                    
                    if ow > 0 and oh > 0:
                        scaled = pil_overlay.resize((ow, oh), Image.Resampling.LANCZOS)
                        scaled.save(ovl_img_path, "PNG")
                        has_overlay_image = True
                        
                        cx_img = int(overlay_pos[0] * target_w)
                        cy_img = int(overlay_pos[1] * target_h)
                        ox_img = cx_img - ow // 2
                        oy_img = cy_img - oh // 2
            except Exception as e:
                print(f"Erro ao processar imagem sobreposta: {e}")

        # 6. Prepara o background estático se ativado
        bg_img_path = os.path.join(temp_dir, f"vfs_bg_{job.id}.png")
        if bg_use and bg_path and os.path.exists(bg_path):
            try:
                with Image.open(bg_path) as img:
                    img_resized = img.resize((target_w, target_h), Image.Resampling.LANCZOS)
                    img_resized.save(bg_img_path, "PNG")
            except Exception as e:
                print(f"Erro ao carregar background {bg_path}: {e}")
                # Fallback para fundo preto
                pil_bg = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 255))
                pil_bg.save(bg_img_path, "PNG")
        else:
            # Cria fundo preto plano
            pil_bg = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 255))
            pil_bg.save(bg_img_path, "PNG")

        # 7. Constrói o comando do FFmpeg com filtros complexos
        codec = params.get("codec", "libx264")
        crf = params.get("crf", 18)
        preset_speed = params.get("preset_speed", "ultrafast")
        remove_metadata = params.get("remove_metadata", True)

        inputs = []
        filter_parts = []
        
        # Input 0: Background ou canvas base
        inputs += ["-loop", "1", "-i", bg_img_path]
        
        # Input 1: Vídeo original
        inputs += ["-i", video_path]
        
        # Controladores de índice de input do FFmpeg
        current_input_idx = 2

        # Subtitles (se existirem)
        sub_input_idx = -1
        if has_subtitle:
            inputs += ["-i", sub_img_path]
            sub_input_idx = current_input_idx
            current_input_idx += 1

        # Overlay (se existir)
        ovl_input_idx = -1
        if has_overlay_image:
            inputs += ["-i", ovl_img_path]
            ovl_input_idx = current_input_idx
            current_input_idx += 1

        # Construção da filter_complex
        # Redimensiona o vídeo
        filter_parts.append(f"[1:v]scale={nw}:{nh}[scaled_vid]")
        
        # Sobrepõe o vídeo no background
        filter_parts.append(f"[0:v][scaled_vid]overlay={ox}:{oy}:shortest=1[base_vid]")
        
        last_out = "[base_vid]"
        
        # Sobrepõe legenda
        if has_subtitle:
            filter_parts.append(f"{last_out}[{sub_input_idx}:v]overlay=0:0[vid_sub]")
            last_out = "[vid_sub]"
            
        # Sobrepõe imagem adicional
        if has_overlay_image:
            filter_parts.append(f"{last_out}[{ovl_input_idx}:v]overlay={ox_img}:{oy_img}[vid_ovl]")
            last_out = "[vid_ovl]"

        filter_complex = ";".join(filter_parts)

        # Monta a linha de comando do FFmpeg
        cmd = [self.wrapper.ffmpeg_path, "-y"] + inputs + [
            "-filter_complex", filter_complex,
            "-map", last_out,
            "-map", "1:a:0?", # Mapeia áudio se existir
            "-shortest"
        ]

        # Configurações de exportação
        if codec == "h264_nvenc" and "h264_nvenc" in self.wrapper.gpu_encoders:
            cmd += ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "constqp", "-qp", str(crf)]
        else:
            cmd += ["-c:v", "libx264", "-preset", preset_speed, "-crf", str(crf)]

        cmd += ["-c:a", "aac", "-b:a", "192k"]

        if remove_metadata:
            cmd += ["-map_metadata", "-1"]

        cmd += [output_path]

        # Executa o processamento
        success = self.wrapper.execute(cmd, total_duration=meta["duration"], progress_callback=prog_cb, cancel_check=cancel_cb)

        # 8. Limpa os arquivos temporários criados
        for temp_file in [bg_img_path, sub_img_path, ovl_img_path]:
            try:
                if os.path.exists(temp_file):
                    os.remove(temp_file)
            except Exception:
                pass

        return success
