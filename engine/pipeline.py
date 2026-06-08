import threading
import queue
import time
from typing import Dict, Any, List, Optional, Callable
from .jobs import VideoJob, JobStatus, JobType
from .ffmpeg_wrapper import FFmpegWrapper

class JobQueue:
    """
    Gerenciador assíncrono de fila de jobs para processamento de vídeo.
    Executa jobs de forma sequencial em uma thread separada para otimizar
    o uso de recursos (CPU/GPU) e evitar concorrência no FFmpeg.
    """

    def __init__(self, wrapper: FFmpegWrapper):
        self.wrapper = wrapper
        self.jobs: List[VideoJob] = []
        self._executors: Dict[JobType, Callable[[VideoJob, Callable[[float], None], Callable[[], bool]], bool]] = {}
        
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        
        # Eventos para callbacks da fila global
        self.on_queue_progress: Optional[Callable[[float], None]] = None # Progresso total da fila (0-100)
        self.on_job_started: Optional[Callable[[VideoJob], None]] = None
        self.on_job_finished: Optional[Callable[[VideoJob], None]] = None
        self.on_queue_finished: Optional[Callable[[str], None]] = None # Mensagem final

        # Registro de executores padrão da engine
        self._register_default_executors()

    def register_executor(self, job_type: JobType,
                          executor: Callable[[VideoJob, Callable[[float], None], Callable[[], bool]], bool]):
        """Registra um executor customizado para um determinado JobType."""
        with self._lock:
            self._executors[job_type] = executor

    def _register_default_executors(self):
        """Registra os executores padrão associados diretamente ao FFmpegWrapper."""
        self.register_executor(JobType.TRIM, self._execute_trim)
        self.register_executor(JobType.CONCAT, self._execute_concat)
        self.register_executor(JobType.ADD_AUDIO, self._execute_add_audio)
        self.register_executor(JobType.EXTRACT_AUDIO, self._execute_extract_audio)
        self.register_executor(JobType.COMPRESS, self._execute_compress)

    def add_job(self, job: VideoJob) -> str:
        """Adiciona um job na fila e inicia o processamento se não estiver rodando."""
        with self._lock:
            self.jobs.append(job)
            job.add_status_callback(self._on_job_status_changed)
            job.add_progress_callback(self._on_job_progress_changed)
        
        self.start()
        return job.id

    def start(self):
        """Inicia a thread de processamento da fila, se já não estiver rodando."""
        with self._lock:
            if self._running:
                return
            self._running = True
            self._thread = threading.Thread(target=self._run_loop, name="VideoForgePipelineThread")
            self._thread.daemon = True
            self._thread.start()

    def stop(self):
        """Para a fila de processamento e cancela todos os jobs correntes/pendentes."""
        with self._lock:
            self._running = False
            for job in self.jobs:
                if job.status in (JobStatus.PENDING, JobStatus.RUNNING):
                    job.request_cancel()
                    if job.status == JobStatus.PENDING:
                        job.set_status(JobStatus.CANCELLED)

    def clear(self):
        """Para a execução e limpa todos os jobs da lista."""
        self.stop()
        with self._lock:
            self.jobs.clear()

    def cancel_job(self, job_id: str):
        """Solicita cancelamento para um job específico."""
        with self._lock:
            for job in self.jobs:
                if job.id == job_id:
                    job.request_cancel()
                    if job.status == JobStatus.PENDING:
                        job.set_status(JobStatus.CANCELLED)
                    break

    def get_progress(self) -> float:
        """Calcula o progresso ponderado de toda a fila (0.0 a 100.0)."""
        with self._lock:
            if not self.jobs:
                return 0.0
            
            total_progress = 0.0
            for job in self.jobs:
                if job.status == JobStatus.COMPLETED:
                    total_progress += 100.0
                elif job.status in (JobStatus.FAILED, JobStatus.CANCELLED):
                    total_progress += 100.0 # Conta como encerrado para fins de progresso global
                elif job.status == JobStatus.RUNNING:
                    total_progress += job.progress
            
            return total_progress / len(self.jobs)

    def _run_loop(self):
        """Loop principal executado na thread de background."""
        while True:
            # Obtém o próximo job pendente
            active_job: Optional[VideoJob] = None
            with self._lock:
                if not self._running:
                    break
                
                # Busca o primeiro pendente
                for job in self.jobs:
                    if job.status == JobStatus.PENDING:
                        active_job = job
                        break
                
                if active_job is None:
                    # Fila vazia ou todos processados
                    self._running = False
                    break
            
            # Executa o job fora do lock principal para não bloquear outras leituras
            self._process_single_job(active_job)
            
        # Ao finalizar a fila por completo
        total_jobs = len(self.jobs)
        completed = sum(1 for j in self.jobs if j.status == JobStatus.COMPLETED)
        failed = sum(1 for j in self.jobs if j.status == JobStatus.FAILED)
        cancelled = sum(1 for j in self.jobs if j.status == JobStatus.CANCELLED)
        
        msg = f"Fila concluída: {completed} sucesso(s)"
        if failed:
            msg += f", {failed} falha(s)"
        if cancelled:
            msg += f", {cancelled} cancelado(s)"
        
        if self.on_queue_finished:
            try:
                self.on_queue_finished(msg)
            except Exception as e:
                print(f"Erro em callback on_queue_finished: {e}")

    def _process_single_job(self, job: VideoJob):
        """Orquestra a execução e tratamento de erro de um único Job."""
        job.set_status(JobStatus.RUNNING)
        if self.on_job_started:
            try:
                self.on_job_started(job)
            except Exception as e:
                print(f"Erro no callback on_job_started: {e}")
                
        executor = self._executors.get(job.type)
        if executor is None:
            job.set_status(JobStatus.FAILED, f"Nenhum executor cadastrado para o tipo {job.type.name}")
            if self.on_job_finished:
                self.on_job_finished(job)
            return

        try:
            # Função utilitária de callback de progresso para passar ao executor
            def prog_cb(pct: float):
                job.update_progress(pct)
                
            # Função utilitária de cancelamento cooperativo
            def cancel_cb() -> bool:
                return job.is_cancelled() or not self._running
                
            success = executor(job, prog_cb, cancel_cb)
            
            if success:
                job.set_status(JobStatus.COMPLETED)
            else:
                if job.is_cancelled() or not self._running:
                    job.set_status(JobStatus.CANCELLED, "Cancelado pelo usuário")
                else:
                    job.set_status(JobStatus.FAILED, "Erro interno durante a execução do FFmpeg")
        except Exception as e:
            job.set_status(JobStatus.FAILED, f"Exceção capturada: {str(e)}")
            
        if self.on_job_finished:
            try:
                self.on_job_finished(job)
            except Exception as e:
                print(f"Erro no callback on_job_finished: {e}")

    # ──── CALLBACKS DE EVENTOS INTERNOS DOS JOBS ────

    def _on_job_status_changed(self, job_id: str, status: JobStatus):
        # Dispara atualização de progresso da fila global quando o status de algum job muda
        if self.on_queue_progress:
            try:
                self.on_queue_progress(self.get_progress())
            except Exception as e:
                print(f"Erro no callback on_queue_progress: {e}")

    def _on_job_progress_changed(self, job_id: str, progress: float):
        # Dispara atualização de progresso da fila global
        if self.on_queue_progress:
            try:
                self.on_queue_progress(self.get_progress())
            except Exception as e:
                print(f"Erro no callback on_queue_progress: {e}")

    # ──── IMPLEMENTAÇÃO DOS EXECUTORES PADRÃO ────

    def _execute_trim(self, job: VideoJob, prog_cb: Callable[[float], None], cancel_cb: Callable[[], bool]) -> bool:
        start = job.params.get("start", 0.0)
        duration = job.params.get("duration", 1.0)
        reencode = job.params.get("reencode", True)
        return self.wrapper.trim(
            input_path=job.inputs[0],
            output_path=job.output,
            start=start,
            duration=duration,
            progress_callback=prog_cb,
            cancel_check=cancel_cb,
            reencode=reencode
        )

    def _execute_concat(self, job: VideoJob, prog_cb: Callable[[float], None], cancel_cb: Callable[[], bool]) -> bool:
        return self.wrapper.concat(
            input_paths=job.inputs,
            output_path=job.output,
            progress_callback=prog_cb,
            cancel_check=cancel_cb
        )

    def _execute_add_audio(self, job: VideoJob, prog_cb: Callable[[float], None], cancel_cb: Callable[[], bool]) -> bool:
        mix = job.params.get("mix", False)
        return self.wrapper.add_audio(
            video_path=job.inputs[0],
            audio_path=job.inputs[1],
            output_path=job.output,
            progress_callback=prog_cb,
            cancel_check=cancel_cb,
            mix=mix
        )

    def _execute_extract_audio(self, job: VideoJob, prog_cb: Callable[[float], None], cancel_cb: Callable[[], bool]) -> bool:
        return self.wrapper.extract_audio(
            video_path=job.inputs[0],
            output_path=job.output,
            progress_callback=prog_cb,
            cancel_check=cancel_cb
        )

    def _execute_compress(self, job: VideoJob, prog_cb: Callable[[float], None], cancel_cb: Callable[[], bool]) -> bool:
        crf = job.params.get("crf", 23)
        preset = job.params.get("preset", "medium")
        codec = job.params.get("codec", "libx264")
        bitrate = job.params.get("target_bitrate_kbps")
        return self.wrapper.compress(
            input_path=job.inputs[0],
            output_path=job.output,
            crf=crf,
            preset=preset,
            codec=codec,
            target_bitrate_kbps=bitrate,
            progress_callback=prog_cb,
            cancel_check=cancel_cb
        )
