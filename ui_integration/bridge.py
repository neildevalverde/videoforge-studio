from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot
from engine.pipeline import JobQueue
from engine.jobs import VideoJob, JobStatus

class QueueBridge(QObject):
    """
    Ponte de integração entre o Pipeline assíncrono (multi-threading nativo)
    e o loop de eventos do PyQt6. Traduz callbacks em sinais Qt seguros.
    """
    
    # Sinais Qt para atualizar a UI com segurança
    job_started = pyqtSignal(str)            # Nome do job iniciado
    job_progress = pyqtSignal(int, str)      # Progresso global (0-100), texto descritivo
    queue_finished = pyqtSignal(str)         # Mensagem de encerramento da fila
    log_emitted = pyqtSignal(str)            # Mensagem de log

    def __init__(self, queue: JobQueue):
        super().__init__()
        self.queue = queue
        
        # Conecta os eventos do pipeline aos métodos locais que emitem os sinais Qt
        self.queue.on_job_started = self._on_job_started
        self.queue.on_job_finished = self._on_job_finished
        self.queue.on_queue_progress = self._on_queue_progress
        self.queue.on_queue_finished = self._on_queue_finished

    def _on_job_started(self, job: VideoJob):
        msg = f"🎬 Iniciando processamento de: {job.name}"
        self.log_emitted.emit(msg)
        self.job_started.emit(job.name)

    def _on_job_finished(self, job: VideoJob):
        if job.status == JobStatus.COMPLETED:
            msg = f"✅ Concluído: {job.name} em {job.get_duration():.1f}s"
        elif job.status == JobStatus.CANCELLED:
            msg = f"⏹ Cancelado: {job.name}"
        else:
            msg = f"❌ Falha: {job.name} - {job.error_message or 'Erro desconhecido'}"
        
        self.log_emitted.emit(msg)

    def _on_queue_progress(self, progress: float):
        # Localiza o job rodando no momento para mostrar detalhes no texto de status
        current_job_name = "Processando..."
        active_job_idx = 0
        total_jobs = len(self.queue.jobs)
        
        for idx, job in enumerate(self.queue.jobs):
            if job.status == JobStatus.RUNNING:
                current_job_name = job.name
                active_job_idx = idx + 1
                # Adiciona o percentual específico do job ativo se disponível
                current_job_name += f" ({int(job.progress)}%)"
                break
            elif job.status == JobStatus.PENDING:
                # O primeiro pendente indica que os anteriores acabaram
                if active_job_idx == 0:
                    active_job_idx = idx
                break
        
        if active_job_idx == 0 and total_jobs > 0:
            active_job_idx = total_jobs
            
        status_text = f"Vídeo {active_job_idx}/{total_jobs}: {current_job_name}"
        self.job_progress.emit(int(progress), status_text)

    def _on_queue_finished(self, msg: str):
        self.log_emitted.emit(f"🏁 {msg}")
        self.queue_finished.emit(msg)
