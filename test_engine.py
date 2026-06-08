import os
import sys
import unittest
import subprocess
import time
from typing import List

# Ajusta path se necessário
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from engine.ffmpeg_wrapper import FFmpegWrapper
from engine.jobs import VideoJob, JobType, JobStatus
from engine.pipeline import JobQueue
from services.render_service import RenderService

class TestVideoForgeEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.wrapper = FFmpegWrapper()
        cls.service = RenderService(cls.wrapper)
        cls.queue = JobQueue(cls.wrapper)
        
        cls.dummy_video = "dummy_test.mp4"
        cls.dummy_bg = "dummy_bg.png"
        cls.dummy_overlay = "dummy_ovl.png"
        cls.output_trim = "output_trimmed.mp4"
        cls.output_montage = "output_montage.mp4"

        # Verifica instalação do FFmpeg
        installed, info = cls.wrapper.check_install()
        if not installed:
            raise unittest.SkipTest("FFmpeg não instalado no sistema. Pulando testes integrados.")
        
        print(f"\n[SETUP] FFmpeg detectado: {info}")
        print("[SETUP] Encoders de GPU detectados:", cls.wrapper.gpu_encoders)

        # Cria arquivos de teste reais usando FFmpeg (geradores virtuais)
        cflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        
        # Vídeo de teste de 3 segundos (1280x720, 30fps) com áudio senoidal
        print("[SETUP] Gerando vídeo de teste virtual...")
        cmd_vid = [
            cls.wrapper.ffmpeg_path, "-y",
            "-f", "lavfi", "-i", "testsrc=duration=3:size=1280x720:rate=30",
            "-f", "lavfi", "-i", "sine=frequency=1000:duration=3",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-shortest",
            cls.dummy_video
        ]
        subprocess.run(cmd_vid, capture_output=True, check=True, creationflags=cflags)

        # Imagem de background de teste (1920x1080 azul)
        print("[SETUP] Gerando imagem de background...")
        cmd_bg = [
            cls.wrapper.ffmpeg_path, "-y",
            "-f", "lavfi", "-i", "color=c=blue:s=1920x1080",
            "-frames:v", "1",
            cls.dummy_bg
        ]
        subprocess.run(cmd_bg, capture_output=True, check=True, creationflags=cflags)

        # Imagem sobreposta de teste (200x200 vermelha com transparência)
        print("[SETUP] Gerando imagem de overlay...")
        cmd_ovl = [
            cls.wrapper.ffmpeg_path, "-y",
            "-f", "lavfi", "-i", "color=c=red:s=200x200",
            "-frames:v", "1",
            cls.dummy_overlay
        ]
        subprocess.run(cmd_ovl, capture_output=True, check=True, creationflags=cflags)

    @classmethod
    def tearDownClass(cls):
        # Limpa todos os arquivos de teste
        for filepath in [cls.dummy_video, cls.dummy_bg, cls.dummy_overlay, cls.output_trim, cls.output_montage]:
            if os.path.exists(filepath):
                try:
                    os.remove(filepath)
                except Exception:
                    pass

    def test_01_metadata_probe(self):
        """Testa se o FFprobe/CV2 extrai os metadados corretos do vídeo gerado."""
        meta = self.wrapper.get_video_metadata(self.dummy_video)
        self.assertEqual(meta["width"], 1280)
        self.assertEqual(meta["height"], 720)
        self.assertAlmostEqual(meta["fps"], 30.0, places=1)
        self.assertGreater(meta["duration"], 2.8)

    def test_02_trim_operation(self):
        """Testa corte rápido de vídeo com relato de progresso."""
        progress_values = []
        def progress_cb(pct: float):
            progress_values.append(pct)

        success = self.wrapper.trim(
            input_path=self.dummy_video,
            output_path=self.output_trim,
            start=0.5,
            duration=1.5,
            progress_callback=progress_cb
        )
        self.assertTrue(success)
        self.assertTrue(os.path.exists(self.output_trim))
        self.assertGreater(len(progress_values), 0)
        
        # Verifica tamanho do arquivo gerado
        meta = self.wrapper.get_video_metadata(self.output_trim)
        self.assertAlmostEqual(meta["duration"], 1.5, places=1)

    def test_03_job_pipeline_execution(self):
        """Testa execução de múltiplos jobs concorrentes e fila assíncrona."""
        self.queue.clear()
        
        # Job 1: Compressão do vídeo trimmed
        job1 = VideoJob(
            job_id="job_test_compress",
            name="Compressing dummy",
            job_type=JobType.COMPRESS,
            inputs=[self.dummy_video],
            output="compressed_test.mp4",
            params={"crf": 28, "preset": "ultrafast"}
        )
        
        # Adiciona na fila
        self.queue.add_job(job1)
        
        # Aguarda terminar
        timeout = 10
        start = time.time()
        while job1.status not in (JobStatus.COMPLETED, JobStatus.FAILED):
            time.sleep(0.1)
            if time.time() - start > timeout:
                self.fail("Timeout aguardando execução do job na fila.")
                
        self.assertEqual(job1.status, JobStatus.COMPLETED)
        self.assertTrue(os.path.exists("compressed_test.mp4"))
        os.remove("compressed_test.mp4")

    def test_04_render_montage_service(self):
        """Testa o serviço completo de renderização do MontageTab via FFmpeg filter complexes."""
        # Registra o executor do render service na queue
        self.queue.register_executor(JobType.MONTAGE, self.service.run_montage_job)
        
        job = VideoJob(
            job_id="job_test_montage",
            name="Montage dummy",
            job_type=JobType.MONTAGE,
            inputs=[self.dummy_video],
            output=self.output_montage,
            params={
                "preset": "TikTok",
                "bg_use": True,
                "bg_path": self.dummy_bg,
                "video_area": (100, 200, 880, 500), # Posiciona e redimensiona
                "overlay_image_path": self.dummy_overlay,
                "overlay_pos": [0.5, 0.2],
                "overlay_scale": 80,
                "subtitle_text": "Legenda de teste\nSegunda linha!",
                "sub_color": "Branco",
                "sub_outline": True,
                "sub_size": 40,
                "sub_align": "Centro",
                "sub_font": "Arial Bold",
                "sub_pos": [0.5, 0.8]
            }
        )
        
        self.queue.clear()
        self.queue.add_job(job)
        
        # Aguarda execução do montage
        timeout = 15
        start = time.time()
        while job.status not in (JobStatus.COMPLETED, JobStatus.FAILED):
            time.sleep(0.1)
            if time.time() - start > timeout:
                self.fail("Timeout aguardando renderização do Montage.")
                
        self.assertEqual(job.status, JobStatus.COMPLETED, msg=f"Job falhou com erro: {job.error_message}")
        self.assertTrue(os.path.exists(self.output_montage))
        
        # O output deve possuir as dimensões do preset TikTok (1080x1920)
        meta = self.wrapper.get_video_metadata(self.output_montage)
        self.assertEqual(meta["width"], 1080)
        self.assertEqual(meta["height"], 1920)

    def test_05_capcut_pipeline_service(self):
        """Testa o processamento automático estilo CapCut com geração de legenda SRT e burn."""
        from services.capcut_service import AutoCapCutPipeline
        self.capcut_pipeline = AutoCapCutPipeline(self.wrapper, self.queue, self.service)
        self.queue.register_executor(JobType.CAPCUT, self.capcut_pipeline.run_capcut_job)

        output_capcut = "output_capcut.mp4"
        job = VideoJob(
            job_id="job_test_capcut",
            name="CapCut dummy",
            job_type=JobType.CAPCUT,
            inputs=[self.dummy_video],
            output=output_capcut,
            params={
                "crf": 18,
                "preset_speed": "ultrafast"
            }
        )

        self.queue.clear()
        self.queue.add_job(job)

        # Aguarda a conclusão
        timeout = 15
        start = time.time()
        while job.status not in (JobStatus.COMPLETED, JobStatus.FAILED):
            time.sleep(0.1)
            if time.time() - start > timeout:
                self.fail("Timeout aguardando processamento do CapCut.")

        self.assertEqual(job.status, JobStatus.COMPLETED, msg=f"Job CapCut falhou: {job.error_message}")
        self.assertTrue(os.path.exists(output_capcut))

        # O output final do CapCut deve ser vertical 1080x1920
        meta = self.wrapper.get_video_metadata(output_capcut)
        self.assertEqual(meta["width"], 1080)
        self.assertEqual(meta["height"], 1920)

        # Limpa arquivo gerado
        if os.path.exists(output_capcut):
            os.remove(output_capcut)

if __name__ == "__main__":
    unittest.main()
