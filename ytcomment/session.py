"""Only profile settings are durable. Never forward a plan or state to disk."""
from copy import deepcopy
from .storage import EncryptedFiles
from .security import DPAPI
import os
import json
from pathlib import Path


class SessionFiles(EncryptedFiles):
    def __init__(self, directory):
        self.directory = Path(directory)
        self.memory = {}
        self.settings = EncryptedFiles(directory, DPAPI()) if os.name == 'nt' else None

    def read(self, name, default=None):
        if name != "profiles.dpapi":
            return deepcopy(self.memory.get(name, default))
        if self.settings:
            return self.settings.read(name, default)
        from .security import SystemVault
        raw = SystemVault("profile-settings").load()
        return raw if raw else deepcopy(default)

    def write(self, name, data):
        if name != "profiles.dpapi":
            self.memory[name] = deepcopy(data)
        elif self.settings:
            self.settings.write(name, data)
        else:
            from .security import SystemVault
            SystemVault("profile-settings").save(json.dumps(data))
