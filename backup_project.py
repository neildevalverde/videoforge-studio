import os
import zipfile
from datetime import datetime
import fnmatch
from pathlib import Path

# Configurações
PROJECT_DIR = Path(__file__).parent.absolute()
BACKUP_DIR = PROJECT_DIR / "backups"
MAX_BACKUPS_TO_KEEP = 10  # Mantém os 10 backups mais recentes

def load_gitignore_patterns():
    """Carrega padrões do .gitignore para ignorar no zip."""
    patterns = [
        "backups",
        "backups/*",
        ".git",
        ".git/*",
        "*.zip",
    ]
    gitignore_path = PROJECT_DIR / ".gitignore"
    if gitignore_path.exists():
        with open(gitignore_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    patterns.append(line)
    return patterns

def should_ignore(path: Path, patterns: list) -> bool:
    """Verifica se o arquivo ou pasta deve ser ignorado com base nos padrões."""
    try:
        rel_path = path.relative_to(PROJECT_DIR).as_posix()
    except ValueError:
        return False
        
    for pattern in patterns:
        if pattern.endswith("/"):
            dir_pat = pattern[:-1]
            if rel_path == dir_pat or rel_path.startswith(dir_pat + "/"):
                return True
        else:
            if fnmatch.fnmatch(rel_path, pattern) or fnmatch.fnmatch(path.name, pattern):
                return True
            if "/" in pattern:
                if fnmatch.fnmatch(rel_path, f"*/{pattern}") or fnmatch.fnmatch(rel_path, f"{pattern}/*"):
                    return True
    return False

def create_backup():
    # Garante que a pasta de backup exista
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    
    # Nome do backup com timestamp
    timestamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    backup_filename = f"videoforge_backup_{timestamp}.zip"
    backup_path = BACKUP_DIR / backup_filename
    
    patterns = load_gitignore_patterns()
    
    print(f"[*] Iniciando backup do projeto em: {backup_path}")
    
    total_files = 0
    with zipfile.ZipFile(backup_path, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for root, dirs, files in os.walk(PROJECT_DIR):
            root_path = Path(root)
            
            # Filtra diretórios para não descer em pastas ignoradas
            dirs_to_keep = []
            for d in dirs:
                dir_path = root_path / d
                if not should_ignore(dir_path, patterns):
                    dirs_to_keep.append(d)
            dirs[:] = dirs_to_keep
            
            for file in files:
                file_path = root_path / file
                if not should_ignore(file_path, patterns):
                    rel_archive_path = file_path.relative_to(PROJECT_DIR)
                    zip_file.write(file_path, rel_archive_path)
                    total_files += 1
                    
    print(f"[+] Backup concluído com sucesso!")
    print(f"[+] Total de arquivos empacotados: {total_files}")
    print(f"[+] Tamanho do arquivo: {backup_path.stat().st_size / 1024:.2f} KB")
    
    clean_old_backups()

def clean_old_backups():
    """Remove backups antigos se exceder o limite MAX_BACKUPS_TO_KEEP."""
    backups = sorted(
        [f for f in BACKUP_DIR.glob("videoforge_backup_*.zip")],
        key=os.path.getmtime
    )
    if len(backups) > MAX_BACKUPS_TO_KEEP:
        to_delete = backups[:-MAX_BACKUPS_TO_KEEP]
        for f in to_delete:
            try:
                f.unlink()
                print(f"[-] Removido backup antigo: {f.name}")
            except Exception as e:
                print(f"[!] Erro ao remover backup antigo {f.name}: {e}")

if __name__ == "__main__":
    create_backup()
