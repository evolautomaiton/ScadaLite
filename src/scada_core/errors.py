"""Gerarchia di eccezioni comune a tutti i sottosistemi."""


class ScadaError(Exception):
    """Base di tutte le eccezioni del framework."""


class ConfigError(ScadaError):
    """Configurazione (YAML/JSON, tabella tag, progetto HMI) non valida."""


class UnknownTagError(ScadaError, KeyError):
    """Il nome del tag non esiste nel registro."""

    def __str__(self) -> str:  # KeyError mette gli apici: qui vogliamo un messaggio leggibile
        return f"tag sconosciuto: {self.args[0]}" if self.args else "tag sconosciuto"


class TagValueError(ScadaError, ValueError):
    """Valore non convertibile nel tipo del tag o fuori range."""


class TagNotWritableError(ScadaError, PermissionError):
    """Tentativo di scrittura su un tag non marcato `writable`."""


class TagCommunicationError(ScadaError):
    """Errore di comunicazione con la sorgente dati (PLC)."""


class SourceNotConnectedError(TagCommunicationError):
    """La sorgente non è connessa."""
