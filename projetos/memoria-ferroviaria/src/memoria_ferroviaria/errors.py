"""Exceções do projeto. As mensagens são exibidas diretamente ao usuário."""

import sqlite3


class MemoriaError(Exception):
    """Erro previsto, com mensagem pronta para o usuário."""


class ConfigError(MemoriaError):
    """Configuração ausente ou inválida."""


class StorageError(MemoriaError):
    """Problema com o HD externo. Interrompe toda operação dependente dele."""


class StorageUnavailable(StorageError):
    """A unidade não existe ou não está acessível."""


class DriveLetterChanged(StorageUnavailable):
    """O volume registrado está conectado, mas em outra letra."""


class WrongVolume(StorageError):
    """A unidade existe, mas não é o HD do projeto."""


class SystemDriveForbidden(StorageError):
    """Tentativa de gravar no disco do sistema."""


class StorageNotInitialized(StorageError):
    """Falta executar init-storage."""


class InsufficientSpace(StorageError):
    """Espaço livre abaixo do mínimo configurado."""


class StorageWriteError(StorageError):
    """Falha de escrita com o volume ainda presente."""


class StorageDisconnected(StorageError):
    """O volume sumiu durante a execução."""


class DatabaseOutdated(StorageError):
    """O banco é mais antigo que os arquivos preservados: continuar perderia registros."""


class BulkCollectionDisabled(MemoriaError):
    """Coleta em massa sem as três condições de autorização."""


class CrawlBlocked(MemoriaError):
    """O site está recusando o acesso; a coleta deve parar."""


class WarcLimitReached(MemoriaError):
    """Os volumes WARC chegaram ao teto configurado."""


class ConnectionLost(MemoriaError):
    """Vários acessos seguidos falharam por rede. O problema parece ser a conexão."""


class ServerUnavailable(ConnectionLost):
    """A internet funciona, mas o site não responde."""


class SessionExpired(MemoriaError):
    """O tempo da sessão acabou antes do próximo acesso."""


class ExtractionBlocked(MemoriaError):
    """Falhas de extração demais em pouco tempo: o site ou o parser mudou."""


class AlreadyRunning(MemoriaError):
    """Outra execução está usando o mesmo armazenamento."""


def is_infrastructure(exc: BaseException) -> bool:
    """Problema do computador, do HD ou do banco: nunca é tratado como falha de uma página."""
    return isinstance(exc, MemoriaError | OSError | MemoryError | sqlite3.Error)
