import time
from enum import Enum, auto
from typing import Dict, Any, List, Optional, Callable

class JobStatus(Enum):
    PENDING = auto()
    RUNNING = auto()
    COMPLETED = auto()
    FAILED = auto()
    CANCELLED = auto()

class JobType(Enum):
    TRIM = auto()
    CONCAT = auto()
    ADD_AUDIO = auto()
    EXTRACT_AUDIO = auto()
    COMPRESS = auto()
    MONTAGE = auto() # Processamento completo com presets, overlays e legendas
    CAPCUT = auto()  # Geração automática de legendas SRT e redimensionamento vertical

class VideoJob:
    """
    Representa uma unidade de trabalho na fila de processamento de vídeos.
    """

    def __init__(self, job_id: str, name: str, job_type: JobType,
                 inputs: List[str], output: str, params: Optional[Dict[str, Any]] = None):
        self.id = job_id
        self.name = name
        self.type = job_type
        self.inputs = inputs
        self.output = output
        self.params = params or {}
        
        self.status = JobStatus.PENDING
        self.progress = 0.0
        self.error_message: Optional[str] = None
        
        self.start_time: Optional[float] = None
        self.end_time: Optional[float] = None
        
        # Callbacks para notificação de progresso e alteração de status
        self._progress_callbacks: List[Callable[[str, float], None]] = []
        self._status_callbacks: List[Callable[[str, JobStatus], None]] = []
        
        self._cancel_requested = False

    def add_progress_callback(self, callback: Callable[[str, float], None]):
        """Adiciona um callback para receber atualizações de progresso (job_id, progresso)."""
        self._progress_callbacks.append(callback)

    def add_status_callback(self, callback: Callable[[str, JobStatus], None]):
        """Adiciona um callback para receber mudanças de estado (job_id, status)."""
        self._status_callbacks.append(callback)

    def update_progress(self, progress: float):
        """Atualiza o progresso do job (0.0 a 100.0) e notifica os callbacks."""
        if self.status != JobStatus.RUNNING:
            # Garante que o progresso só seja reportado se o job estiver rodando
            self.set_status(JobStatus.RUNNING)
            
        self.progress = float(progress)
        for cb in self._progress_callbacks:
            try:
                cb(self.id, self.progress)
            except Exception as e:
                print(f"Erro em callback de progresso do Job {self.id}: {e}")

    def set_status(self, status: JobStatus, error_message: Optional[str] = None):
        """Altera o status do job, marca timestamps e notifica os callbacks."""
        if self.status == status:
            return
            
        self.status = status
        if status == JobStatus.RUNNING:
            self.start_time = time.time()
        elif status in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED):
            self.end_time = time.time()
            if status == JobStatus.COMPLETED:
                self.progress = 100.0
            if error_message:
                self.error_message = error_message
                
        for cb in self._status_callbacks:
            try:
                cb(self.id, self.status)
            except Exception as e:
                print(f"Erro em callback de status do Job {self.id}: {e}")

    def request_cancel(self):
        """Solicita o cancelamento amigável deste job."""
        self._cancel_requested = True

    def is_cancelled(self) -> bool:
        """Retorna True se o cancelamento foi solicitado."""
        return self._cancel_requested

    def get_duration(self) -> float:
        """Retorna o tempo de execução do job em segundos."""
        if self.start_time is None:
            return 0.0
        end = self.end_time or time.time()
        return end - self.start_time

    def to_dict(self) -> Dict[str, Any]:
        """Serializa o estado do job em um dicionário para logs ou visualizações."""
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type.name,
            "inputs": self.inputs,
            "output": self.output,
            "params": self.params,
            "status": self.status.name,
            "progress": self.progress,
            "error_message": self.error_message,
            "duration": self.get_duration()
        }

    def __repr__(self) -> str:
        return f"<VideoJob id={self.id} name='{self.name}' type={self.type.name} status={self.status.name} progress={self.progress:.1f}%>"
