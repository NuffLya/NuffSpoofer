import os
import sys
import ctypes
import winreg
import random
import string
import subprocess
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext
import threading
import json
import base64
import shutil
from datetime import datetime
from pathlib import Path


# ============================================================
# УТИЛИТЫ
# ============================================================

def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin()
    except Exception:
        return False


def request_admin():
    if not is_admin():
        ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable,
            f'"{os.path.abspath(__file__)}"', None, 1
        )
        sys.exit(0)


def generate_hwid(length=32):
    return ''.join(random.choices('0123456789ABCDEF', k=length))


def generate_guid():
    return '{' + '-'.join([
        generate_hwid(8), generate_hwid(4), generate_hwid(4),
        generate_hwid(4), generate_hwid(12)
    ]) + '}'


def generate_mac():
    mac = [random.randint(0x00, 0xFF) for _ in range(6)]
    mac[0] = (mac[0] & 0xFE) | 0x02
    return ''.join([f'{x:02X}' for x in mac])


# ============================================================
# РЕЕСТР + БЭКАП
# ============================================================

class RegistryManager:
    def __init__(self, log_callback=None):
        self.log = log_callback or print
        self.backup_file = "nuffspoofer_backup.json"
        self.backup_data = {}
        self.deleted_keys = []
        self._load_existing_backup()

    def _load_existing_backup(self):
        if not os.path.exists(self.backup_file):
            return
        try:
            with open(self.backup_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            self.backup_data = data.get("data", {})
            self.deleted_keys = data.get("deleted_keys", [])
            self.log(f"[i] Бэкап загружен: {len(self.backup_data)} значений, "
                     f"{len(self.deleted_keys)} ключей")
        except Exception as e:
            self.log(f"[!] Не удалось прочитать старый бэкап: {e}")

    def get_value(self, key_path, value_name, hive=winreg.HKEY_LOCAL_MACHINE):
        try:
            key = winreg.OpenKey(hive, key_path, 0, winreg.KEY_READ)
            value, reg_type = winreg.QueryValueEx(key, value_name)
            winreg.CloseKey(key)
            return value, reg_type
        except FileNotFoundError:
            return None, None
        except Exception as e:
            self.log(f"[!] Ошибка чтения {key_path}\\{value_name}: {e}")
            return None, None

    def backup_value(self, key_path, value_name, hive=winreg.HKEY_LOCAL_MACHINE):
        try:
            value, reg_type = self.get_value(key_path, value_name, hive)
            if value is None:
                return False

            hive_name = "HKLM" if hive == winreg.HKEY_LOCAL_MACHINE else "HKCU"
            backup_key = f"{hive_name}\\{key_path}\\{value_name}"

            if isinstance(value, bytes):
                value_encoded = base64.b64encode(value).decode('utf-8')
                is_binary = True
            else:
                value_encoded = value
                is_binary = False

            self.backup_data[backup_key] = {
                "value": value_encoded,
                "type": reg_type,
                "hive": hive_name,
                "is_binary": is_binary
            }
            return True
        except Exception as e:
            self.log(f"[!] Ошибка бэкапа {key_path}\\{value_name}: {e}")
            return False

    def set_value(self, key_path, value_name, value,
                  value_type=winreg.REG_SZ, hive=winreg.HKEY_LOCAL_MACHINE):
        try:
            self.backup_value(key_path, value_name, hive)

            try:
                key = winreg.OpenKey(hive, key_path, 0, winreg.KEY_SET_VALUE)
            except FileNotFoundError:
                key = winreg.CreateKey(hive, key_path)

            winreg.SetValueEx(key, value_name, 0, value_type, value)
            winreg.CloseKey(key)

            if isinstance(value, bytes):
                display_value = f"<binary {len(value)} bytes>"
            else:
                display_value = str(value)[:60]

            self.log(f"[✓] {key_path}\\{value_name} → {display_value}")
            return True
        except Exception as e:
            self.log(f"[!] Ошибка записи {key_path}\\{value_name}: {e}")
            return False

    def _dump_key_recursive(self, key, key_path, hive_name):
        result = {"values": [], "subkeys": {}}
        try:
            i = 0
            while True:
                try:
                    name, value, reg_type = winreg.EnumValue(key, i)
                    if isinstance(value, bytes):
                        value = base64.b64encode(value).decode('utf-8')
                        is_bin = True
                    else:
                        is_bin = False
                    result["values"].append({
                        "name": name, "value": value,
                        "type": reg_type, "is_binary": is_bin
                    })
                    i += 1
                except OSError:
                    break
        except Exception:
            pass

        try:
            i = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(key, i)
                    sub_key = winreg.OpenKey(key, sub_name, 0, winreg.KEY_READ)
                    result["subkeys"][sub_name] = self._dump_key_recursive(
                        sub_key, f"{key_path}\\{sub_name}", hive_name
                    )
                    winreg.CloseKey(sub_key)
                    i += 1
                except OSError:
                    break
        except Exception:
            pass

        return result

    def delete_key_with_backup(self, key_path, hive=winreg.HKEY_LOCAL_MACHINE):
        try:
            hive_name = "HKLM" if hive == winreg.HKEY_LOCAL_MACHINE else "HKCU"
            key = winreg.OpenKey(hive, key_path, 0, winreg.KEY_READ)
            dump = self._dump_key_recursive(key, key_path, hive_name)
            winreg.CloseKey(key)

            self.deleted_keys.append({
                "hive": hive_name,
                "path": key_path,
                "dump": dump,
                "timestamp": datetime.now().isoformat()
            })

            winreg.DeleteKey(hive, key_path)
            self.log(f"[✓] Удалён ключ (с бэкапом): {key_path}")
            return True
        except FileNotFoundError:
            return False
        except Exception as e:
            self.log(f"[!] Ошибка удаления ключа {key_path}: {e}")
            return False

    def save_backup(self):
        try:
            backup = {
                "timestamp": datetime.now().isoformat(),
                "version": "2.1",
                "data": self.backup_data,
                "deleted_keys": self.deleted_keys
            }
            with open(self.backup_file, 'w', encoding='utf-8') as f:
                json.dump(backup, f, indent=4, ensure_ascii=False)
            self.log(f"[✓] Бэкап сохранён: {self.backup_file} "
                     f"({len(self.backup_data)} значений, {len(self.deleted_keys)} ключей)")
            return True
        except Exception as e:
            self.log(f"[!] Ошибка сохранения бэкапа: {e}")
            return False

    def backup_only(self, targets):
        saved_values = 0
        saved_keys = 0
        for hive, key_path, value_name in targets:
            hive_name = "HKLM" if hive == winreg.HKEY_LOCAL_MACHINE else "HKCU"
            if value_name is not None:
                if self.backup_value(key_path, value_name, hive):
                    saved_values += 1
            else:
                try:
                    key = winreg.OpenKey(hive, key_path, 0, winreg.KEY_READ)
                    dump = self._dump_key_recursive(key, key_path, hive_name)
                    winreg.CloseKey(key)
                    self.deleted_keys.append({
                        "hive": hive_name,
                        "path": key_path,
                        "dump": dump,
                        "timestamp": datetime.now().isoformat()
                    })
                    saved_keys += 1
                except FileNotFoundError:
                    pass
                except Exception as e:
                    self.log(f"[!] Не удалось сдампить ключ {key_path}: {e}")

        self.log(f"[✓] Бэкап-онли: значений {saved_values}, ключей {saved_keys}")
        return saved_values > 0 or saved_keys > 0

    def _restore_key_recursive(self, hive, base_path, dump):
        key = winreg.CreateKey(hive, base_path)
        for v in dump.get("values", []):
            value = v["value"]
            if v.get("is_binary"):
                value = base64.b64decode(value)
            winreg.SetValueEx(key, v["name"], 0, v["type"], value)
        winreg.CloseKey(key)

        for sub_name, sub_dump in dump.get("subkeys", {}).items():
            self._restore_key_recursive(hive, f"{base_path}\\{sub_name}", sub_dump)

    def restore_from_backup(self):
        if not self.backup_data and not self.deleted_keys:
            self.log("[!] Нет данных для восстановления")
            return False

        success = 0
        total = 0

        for backup_key, data in self.backup_data.items():
            total += 1
            try:
                parts = backup_key.split("\\")
                hive_str = parts[0]
                value_name = parts[-1]
                key_path = "\\".join(parts[1:-1])
                hive = winreg.HKEY_LOCAL_MACHINE if hive_str == "HKLM" else winreg.HKEY_CURRENT_USER

                value = data["value"]
                if data.get("is_binary", False):
                    value = base64.b64decode(value)

                key = winreg.CreateKey(hive, key_path)
                winreg.SetValueEx(key, value_name, 0, data["type"], value)
                winreg.CloseKey(key)

                self.log(f"[✓] Восстановлено значение: {backup_key}")
                success += 1
            except Exception as e:
                self.log(f"[!] Ошибка восстановления {backup_key}: {e}")

        for entry in self.deleted_keys:
            total += 1
            try:
                hive = winreg.HKEY_LOCAL_MACHINE if entry["hive"] == "HKLM" else winreg.HKEY_CURRENT_USER
                self._restore_key_recursive(hive, entry["path"], entry["dump"])
                self.log(f"[✓] Восстановлен ключ: {entry['path']}")
                success += 1
            except Exception as e:
                self.log(f"[!] Ошибка восстановления ключа {entry['path']}: {e}")

        self.log(f"\n[✓] Восстановлено: {success}/{total}")
        return success > 0


# ============================================================
# СПУФЕР
# ============================================================

class HWIDSpoofer:
    def __init__(self, log_callback=None):
        self.log = log_callback or print
        self.reg = RegistryManager(log_callback)

    def spoof_machine_guid(self):
        self.log("\n[*] === MACHINE GUID ===")
        return self.reg.set_value(
            r"SOFTWARE\Microsoft\Cryptography", "MachineGuid", generate_guid()
        )

    def spoof_hwid_profile(self):
        self.log("\n[*] === HWID PROFILE ===")
        return self.reg.set_value(
            r"SYSTEM\CurrentControlSet\Control\IDConfigDB\Hardware Profiles\0001",
            "HwProfileGuid", generate_guid()
        )

    def spoof_system_info(self):
        self.log("\n[*] === SYSTEM INFO ===")
        path = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
        ok = True
        ok &= self.reg.set_value(
            path, "ProductId",
            '-'.join([str(random.randint(10000, 99999)) for _ in range(5)])
        )
        ok &= self.reg.set_value(
            path, "InstallDate",
            random.randint(1500000000, 1700000000), winreg.REG_DWORD
        )
        return ok

    def _adapter_supports_network_address(self, key_path):
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_READ)
        except FileNotFoundError:
            return False, None

        found = None
        try:
            i = 0
            while True:
                try:
                    name, _, _ = winreg.EnumValue(key, i)
                    if name.lower() in ("networkaddress", "*networkaddress"):
                        found = name
                        break
                    i += 1
                except OSError:
                    break
        finally:
            winreg.CloseKey(key)

        return (found is not None), found

    def spoof_mac_addresses(self):
        self.log("\n[*] === MAC-АДРЕСА ===")
        base_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e972-e325-11ce-bfc1-08002be10318}"

        supported = []
        unsupported = []

        for i in range(30):
            key_path = f"{base_path}\\{i:04d}"
            try:
                tk_ = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_READ)
                winreg.CloseKey(tk_)
            except FileNotFoundError:
                continue

            ok, param_name = self._adapter_supports_network_address(key_path)
            if ok:
                supported.append((key_path, param_name))
            else:
                unsupported.append(key_path)

        if unsupported:
            self.log(f"[i] Адаптеров без NetworkAddress: {len(unsupported)} (пропущены)")

        if not supported:
            self.log("[!] Ни один адаптер не поддерживает смену MAC через реестр. "
                     "Блок MAC пропущен.")
            return False

        spoofed = 0
        for key_path, param_name in supported:
            if self.reg.set_value(key_path, param_name, generate_mac()):
                spoofed += 1

        if spoofed:
            self.log(f"[✓] Подменено MAC: {spoofed} (параметр {supported[0][1]})")
            self._restart_network_adapters()
        return spoofed > 0

    def _restart_network_adapters(self):
        try:
            result = subprocess.run(
                ["netsh", "interface", "show", "interface"],
                capture_output=True, text=True, timeout=10
            )
            adapters = []
            for line in result.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 4 and parts[0] in ("Enabled", "Disabled"):
                    adapters.append(" ".join(parts[3:]))

            for name in adapters:
                subprocess.run(["netsh", "interface", "set", "interface", name, "disable"],
                               capture_output=True, timeout=10)
                subprocess.run(["netsh", "interface", "set", "interface", name, "enable"],
                               capture_output=True, timeout=10)
            self.log("[i] Адаптеры перезагружены (MAC применён).")
        except Exception as e:
            self.log(f"[!] Не удалось перезагрузить адаптеры: {e}. "
                     f"Перезагрузите систему вручную.")

    def spoof_disk_serials(self):
        self.log("\n[*] === DISK SERIALS (безопасно) ===")
        ok = False
        disk_models = [
            "Samsung SSD 980 PRO 1TB", "WD Black SN850X 1TB",
            "Kingston KC3000 1024GB", "Crucial P5 Plus 1TB",
            "Seagate FireCuda 530 1TB"
        ]

        for base_path in [
            r"SYSTEM\CurrentControlSet\Enum\SCSI",
            r"SYSTEM\CurrentControlSet\Enum\IDE",
            r"SYSTEM\CurrentControlSet\Enum\NVME"
        ]:
            try:
                base_key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_path, 0, winreg.KEY_READ)
            except FileNotFoundError:
                continue

            i = 0
            while True:
                try:
                    disk_key_name = winreg.EnumKey(base_key, i)
                except OSError:
                    break
                disk_path = f"{base_path}\\{disk_key_name}"
                try:
                    sub_key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, disk_path, 0, winreg.KEY_READ)
                except FileNotFoundError:
                    i += 1
                    continue

                j = 0
                while True:
                    try:
                        instance_name = winreg.EnumKey(sub_key, j)
                    except OSError:
                        break
                    instance_path = f"{disk_path}\\{instance_name}"
                    new_serial = ''.join(random.choices(string.ascii_uppercase + string.digits, k=20))

                    dev_params = f"{instance_path}\\Device Parameters"
                    try:
                        tk_ = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, dev_params, 0, winreg.KEY_READ)
                        winreg.CloseKey(tk_)
                        if self.reg.set_value(dev_params, "SerialNumber", new_serial):
                            ok = True
                    except FileNotFoundError:
                        pass

                    j += 1
                winreg.CloseKey(sub_key)
                i += 1
            winreg.CloseKey(base_key)

        scsi_path = r"HARDWARE\DEVICEMAP\Scsi"
        try:
            scsi_key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, scsi_path, 0, winreg.KEY_READ)
            i = 0
            while True:
                try:
                    port_name = winreg.EnumKey(scsi_key, i)
                except OSError:
                    break
                port_path = f"{scsi_path}\\{port_name}\\Scsi Bus 0"
                try:
                    sub_key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, port_path, 0, winreg.KEY_READ)
                except FileNotFoundError:
                    i += 1
                    continue
                j = 0
                while True:
                    try:
                        target_name = winreg.EnumKey(sub_key, j)
                    except OSError:
                        break
                    target_path = f"{port_path}\\{target_name}"
                    if self.reg.set_value(target_path, "Identifier", random.choice(disk_models)):
                        ok = True
                    j += 1
                winreg.CloseKey(sub_key)
                i += 1
            winreg.CloseKey(scsi_key)
        except FileNotFoundError:
            pass

        self.log(f"[i] Disk serials: {'изменено' if ok else 'не изменено'}")
        return ok

    def spoof_smbios(self):
        self.log("\n[*] === SMBIOS ===")
        path = r"SYSTEM\CurrentControlSet\Control\SystemInformation"
        fake_manufacturer = random.choice(["ASUS", "Gigabyte", "MSI", "ASRock"])
        fake_product = f"{fake_manufacturer}-{generate_hwid(8)}"
        fake_version = f"v{random.randint(1, 9)}.{random.randint(0, 9)}"
        ok = True
        ok &= self.reg.set_value(path, "SystemManufacturer", fake_manufacturer)
        ok &= self.reg.set_value(path, "SystemProductName", fake_product)
        ok &= self.reg.set_value(path, "BIOSVersion", fake_version)
        return ok

    def clean_anticheat_traces(self):
        self.log("\n[*] === ОЧИСТКА АНТИЧИТОВ ===")
        paths = [
            os.path.expandvars(r"%PROGRAMDATA%\EasyAntiCheat"),
            os.path.expandvars(r"%LOCALAPPDATA%\EasyAntiCheat"),
            os.path.expandvars(r"%PROGRAMDATA%\BattlEye"),
            os.path.expandvars(r"%APPDATA%\BattlEye"),
        ]
        cleaned = 0
        for path in paths:
            if os.path.exists(path):
                try:
                    shutil.rmtree(path)
                    self.log(f"[✓] Удалено: {path}")
                    cleaned += 1
                except Exception as e:
                    self.log(f"[!] Не удалось удалить {path}: {e}")

        for rp in [r"SOFTWARE\EasyAntiCheat", r"SOFTWARE\BattlEye"]:
            if self.reg.delete_key_with_backup(rp):
                cleaned += 1

        self.log(f"[✓] Очищено: {cleaned}")
        return cleaned > 0

    def clean_system_traces(self):
        self.log("\n[*] === ОЧИСТКА СИСТЕМНЫХ СЛЕДОВ ===")
        cleaned = 0
        for path in [
            os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Recent"),
            os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Explorer\RecentDocs"),
        ]:
            if os.path.exists(path):
                try:
                    for file in Path(path).iterdir():
                        if file.is_file():
                            file.unlink()
                    self.log(f"[✓] Очищено: {path}")
                    cleaned += 1
                except Exception as e:
                    self.log(f"[!] Ошибка очистки {path}: {e}")
        return cleaned > 0

    def spoof_full(self, options=None):
        self.log("\n" + "=" * 60)
        self.log("[*] ЗАПУСК ПОЛНОЙ ПОДМЕНЫ HWID v2.1")
        self.log("=" * 60)

        if options is None:
            options = {
                "machine_guid": True, "hwid_profile": True,
                "system_info": True, "mac_addresses": True,
                "disk_serials": True, "smbios": True,
                "clean_anticheat": True, "clean_traces": True,
            }

        results = {}
        try:
            if options.get("machine_guid"):
                results["machine_guid"] = self.spoof_machine_guid()
            if options.get("hwid_profile"):
                results["hwid_profile"] = self.spoof_hwid_profile()
            if options.get("system_info"):
                results["system_info"] = self.spoof_system_info()
            if options.get("mac_addresses"):
                results["mac_addresses"] = self.spoof_mac_addresses()
            if options.get("disk_serials"):
                results["disk_serials"] = self.spoof_disk_serials()
            if options.get("smbios"):
                results["smbios"] = self.spoof_smbios()
            if options.get("clean_anticheat"):
                results["clean_anticheat"] = self.clean_anticheat_traces()
            if options.get("clean_traces"):
                results["clean_traces"] = self.clean_system_traces()

            self.reg.save_backup()
            ok_count = sum(1 for v in results.values() if v)
            self.log("\n" + "=" * 60)
            self.log(f"[✓] Подмена завершена: {ok_count}/{len(results)} блоков успешно")
            self.log("[!] Рекомендуется перезагрузка системы")
            self.log("=" * 60)
            return ok_count > 0
        except Exception as e:
            self.log(f"\n[!] КРИТИЧЕСКАЯ ОШИБКА: {e}")
            return False

    def restore(self):
        self.log("\n" + "=" * 60)
        self.log("[*] ВОССТАНОВЛЕНИЕ ИЗ БЭКАПА")
        self.log("=" * 60)
        if not self.reg.backup_data and not self.reg.deleted_keys:
            self.log("[!] Бэкап пуст или не найден")
            return False
        return self.reg.restore_from_backup()

    def backup_only(self):
        self.log("\n" + "=" * 60)
        self.log("[*] РЕЖИМ «ТОЛЬКО БЭКАП» — ИЗМЕНЕНИЯ НЕ ВНОСЯТСЯ")
        self.log("=" * 60)

        HKLM = winreg.HKEY_LOCAL_MACHINE
        targets = [
            (HKLM, r"SOFTWARE\Microsoft\Cryptography", "MachineGuid"),
            (HKLM, r"SYSTEM\CurrentControlSet\Control\IDConfigDB\Hardware Profiles\0001", "HwProfileGuid"),
            (HKLM, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "ProductId"),
            (HKLM, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "InstallDate"),
            (HKLM, r"SYSTEM\CurrentControlSet\Control\SystemInformation", "SystemManufacturer"),
            (HKLM, r"SYSTEM\CurrentControlSet\Control\SystemInformation", "SystemProductName"),
            (HKLM, r"SYSTEM\CurrentControlSet\Control\SystemInformation", "BIOSVersion"),
        ]

        base_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e972-e325-11ce-bfc1-08002be10318}"
        for i in range(30):
            kp = f"{base_path}\\{i:04d}"
            try:
                tk_ = winreg.OpenKey(HKLM, kp, 0, winreg.KEY_READ)
                winreg.CloseKey(tk_)
                targets.append((HKLM, kp, None))
            except FileNotFoundError:
                continue

        for base in [
            r"SYSTEM\CurrentControlSet\Enum\SCSI",
            r"SYSTEM\CurrentControlSet\Enum\IDE",
            r"SYSTEM\CurrentControlSet\Enum\NVME",
            r"HARDWARE\DEVICEMAP\Scsi",
        ]:
            try:
                tk_ = winreg.OpenKey(HKLM, base, 0, winreg.KEY_READ)
                winreg.CloseKey(tk_)
                targets.append((HKLM, base, None))
            except FileNotFoundError:
                continue

        for rp in [r"SOFTWARE\EasyAntiCheat", r"SOFTWARE\BattlEye"]:
            try:
                tk_ = winreg.OpenKey(HKLM, rp, 0, winreg.KEY_READ)
                winreg.CloseKey(tk_)
                targets.append((HKLM, rp, None))
            except FileNotFoundError:
                continue

        ok = self.reg.backup_only(targets)
        if ok:
            self.reg.save_backup()
            self.log("[✓] Состояние сохранено. Изменения НЕ вносились.")
        else:
            self.log("[!] Нечего сохранять.")
        return ok

    # ---------- СРАВНЕНИЕ БЫЛО → СТАЛО ----------

    def get_comparison(self):
        """
        Возвращает список (label, old_value, current_value) для ключевых параметров.
        old_value берётся из backup_data (то, что было до первого изменения),
        current_value читается из реестра сейчас.
        """
        rows = []

        checks = [
            ("MachineGuid", r"SOFTWARE\Microsoft\Cryptography", "MachineGuid", winreg.HKEY_LOCAL_MACHINE),
            ("HwProfileGuid", r"SYSTEM\CurrentControlSet\Control\IDConfigDB\Hardware Profiles\0001", "HwProfileGuid", winreg.HKEY_LOCAL_MACHINE),
            ("ProductId", r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "ProductId", winreg.HKEY_LOCAL_MACHINE),
            ("InstallDate", r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "InstallDate", winreg.HKEY_LOCAL_MACHINE),
            ("SystemManufacturer", r"SYSTEM\CurrentControlSet\Control\SystemInformation", "SystemManufacturer", winreg.HKEY_LOCAL_MACHINE),
            ("SystemProductName", r"SYSTEM\CurrentControlSet\Control\SystemInformation", "SystemProductName", winreg.HKEY_LOCAL_MACHINE),
            ("BIOSVersion", r"SYSTEM\CurrentControlSet\Control\SystemInformation", "BIOSVersion", winreg.HKEY_LOCAL_MACHINE),
        ]

        for label, path, value_name, hive in checks:
            old = "—"
            hive_str = "HKLM" if hive == winreg.HKEY_LOCAL_MACHINE else "HKCU"
            bkey = f"{hive_str}\\{path}\\{value_name}"
            if bkey in self.reg.backup_data:
                old_raw = self.reg.backup_data[bkey]["value"]
                if isinstance(old_raw, str) and len(old_raw) > 40:
                    old = old_raw[:40] + "..."
                else:
                    old = str(old_raw)

            current, _ = self.reg.get_value(path, value_name, hive)
            if current is None:
                cur = "N/A"
            elif isinstance(current, bytes):
                cur = f"<binary {len(current)} bytes>"
            else:
                cur = str(current)
                if len(cur) > 40:
                    cur = cur[:40] + "..."

            rows.append((label, old, cur))

        return rows

    def get_current_hwid_info(self):
        info = {}
        try:
            v, _ = self.reg.get_value(r"SOFTWARE\Microsoft\Cryptography", "MachineGuid")
            info["MachineGuid"] = v or "N/A"
            v, _ = self.reg.get_value(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "ProductId")
            info["ProductId"] = v or "N/A"
            v, _ = self.reg.get_value(r"SYSTEM\CurrentControlSet\Control\SystemInformation", "SystemProductName")
            info["SystemProduct"] = v or "N/A"
        except Exception as e:
            self.log(f"[!] Ошибка чтения HWID: {e}")
        return info


# ============================================================
# GUI
# ============================================================

class HWIDSpooferGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("NuffSpoofer v2.1 by NuffLya")
        self.root.geometry("1100x760")
        self.root.resizable(False, False)
        self.root.configure(bg="#1a1a1a")

        if not is_admin():
            messagebox.showerror("Ошибка", "Запустите от имени администратора!")
            self.root.destroy()
            return

        self.spoofer = HWIDSpoofer(log_callback=self.log)
        self._build_ui()
        self.load_current_hwid()
        self.refresh_comparison()

    def log(self, message):
        self.root.after(0, lambda m=message: self._log_ui(m))

    def _log_ui(self, message):
        self.log_text.insert(tk.END, message + "\n")
        self.log_text.see(tk.END)

    def _build_ui(self):
        # ---------- заголовок ----------
        header = tk.Frame(self.root, bg="#0d0d0d", height=70)
        header.pack(fill=tk.X)
        tk.Label(header, text="⚡ NUFFSPOOFER v2.1 ⚡",
                 font=("Consolas", 22, "bold"), fg="#00ff41", bg="#0d0d0d").pack(pady=15)
        tk.Label(header, text="HWID spoofer | Полный бэкап | Сравнение БЫЛО → СТАЛО",
                 font=("Consolas", 9), fg="#888888", bg="#0d0d0d").pack()

        # ---------- основной контейнер: слева инфо, справа сравнение ----------
        top = tk.Frame(self.root, bg="#1a1a1a")
        top.pack(padx=10, pady=5, fill=tk.X)

        # левая колонка — текущий HWID
        left_frame = tk.LabelFrame(top, text="Текущий HWID",
                                   font=("Consolas", 10, "bold"), bg="#1a1a1a", fg="#00ff41",
                                   bd=2, relief=tk.GROOVE)
        left_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 5))

        self.hwid_info_text = tk.Text(left_frame, height=5, font=("Consolas", 9),
                                      bg="#0d0d0d", fg="#00ff41", wrap=tk.WORD,
                                      state=tk.DISABLED)
        self.hwid_info_text.pack(padx=5, pady=5, fill=tk.BOTH, expand=True)

        # правая колонка — сравнение БЫЛО → СТАЛО
        right_frame = tk.LabelFrame(top, text="Сравнение: БЫЛО → СТАЛО",
                                    font=("Consolas", 10, "bold"), bg="#1a1a1a", fg="#ffaa00",
                                    bd=2, relief=tk.GROOVE)
        right_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(5, 0))

        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Treeview",
                        background="#0d0d0d", foreground="#e0e0e0",
                        fieldbackground="#0d0d0d",
                        font=("Consolas", 8), rowheight=20)
        style.configure("Treeview.Heading",
                        background="#1a1a1a", foreground="#00ff41",
                        font=("Consolas", 8, "bold"))
        style.map("Treeview", background=[("selected", "#223322")])

        self.compare_tree = ttk.Treeview(
            right_frame,
            columns=("param", "old", "new"),
            show="headings",
            height=7
        )
        self.compare_tree.heading("param", text="Параметр")
        self.compare_tree.heading("old", text="БЫЛО")
        self.compare_tree.heading("new", text="СТАЛО")
        self.compare_tree.column("param", width=130, anchor=tk.W)
        self.compare_tree.column("old", width=150, anchor=tk.W)
        self.compare_tree.column("new", width=150, anchor=tk.W)
        self.compare_tree.pack(padx=5, pady=5, fill=tk.BOTH, expand=True)

        # ---------- параметры ----------
        options_frame = tk.LabelFrame(self.root, text="Параметры",
                                      font=("Consolas", 10, "bold"), bg="#1a1a1a", fg="#00ff41",
                                      bd=2, relief=tk.GROOVE)
        options_frame.pack(padx=10, pady=5, fill=tk.X)

        inner = tk.Frame(options_frame, bg="#1a1a1a")
        inner.pack(padx=10, pady=5)
        left = tk.Frame(inner, bg="#1a1a1a")
        left.grid(row=0, column=0, sticky=tk.W, padx=10)
        right = tk.Frame(inner, bg="#1a1a1a")
        right.grid(row=0, column=1, sticky=tk.W, padx=10)

        self.opt_machine_guid = tk.BooleanVar(value=True)
        self.opt_hwid_profile = tk.BooleanVar(value=True)
        self.opt_system_info = tk.BooleanVar(value=True)
        self.opt_mac = tk.BooleanVar(value=True)

        for text, var in [
            ("Machine GUID", self.opt_machine_guid),
            ("HWID Profile", self.opt_hwid_profile),
            ("System Info", self.opt_system_info),
            ("MAC Addresses", self.opt_mac),
        ]:
            tk.Checkbutton(left, text=text, variable=var,
                           font=("Consolas", 9), bg="#1a1a1a", fg="#ffffff",
                           selectcolor="#0d0d0d", activebackground="#1a1a1a").pack(anchor=tk.W)

        self.opt_disk = tk.BooleanVar(value=True)
        self.opt_smbios = tk.BooleanVar(value=True)
        self.opt_clean_ac = tk.BooleanVar(value=True)
        self.opt_clean_traces = tk.BooleanVar(value=True)

        for text, var in [
            ("Disk Serials (safe)", self.opt_disk),
            ("SMBIOS", self.opt_smbios),
            ("Clean EAC/BE", self.opt_clean_ac),
            ("Clean system traces", self.opt_clean_traces),
        ]:
            tk.Checkbutton(right, text=text, variable=var,
                           font=("Consolas", 9), bg="#1a1a1a", fg="#ffffff",
                           selectcolor="#0d0d0d", activebackground="#1a1a1a").pack(anchor=tk.W)

        # ---------- кнопки ----------
        btn_frame = tk.Frame(self.root, bg="#1a1a1a")
        btn_frame.pack(pady=8)

        self.spoof_btn = tk.Button(btn_frame, text="🚀 ПОДМЕНИТЬ HWID",
                                   command=self.run_spoof,
                                   font=("Consolas", 12, "bold"),
                                   bg="#00aa00", fg="white", width=20, height=2)
        self.spoof_btn.grid(row=0, column=0, padx=4)

        self.restore_btn = tk.Button(btn_frame, text="⚠️ ВОССТАНОВИТЬ",
                                     command=self.run_restore,
                                     font=("Consolas", 12, "bold"),
                                     bg="#ff6600", fg="white", width=20, height=2)
        self.restore_btn.grid(row=0, column=1, padx=4)

        self.backup_btn = tk.Button(btn_frame, text="💾 ТОЛЬКО БЭКАП",
                                    command=self.run_backup_only,
                                    font=("Consolas", 12, "bold"),
                                    bg="#1a6fff", fg="white", width=20, height=2)
        self.backup_btn.grid(row=0, column=2, padx=4)

        self.refresh_btn = tk.Button(btn_frame, text="🔄 ОБНОВИТЬ СРАВНЕНИЕ",
                                     command=self.refresh_comparison,
                                     font=("Consolas", 10, "bold"),
                                     bg="#444444", fg="white", width=20, height=2)
        self.refresh_btn.grid(row=0, column=3, padx=4)

        # ---------- лог ----------
        log_frame = tk.LabelFrame(self.root, text="Лог",
                                  font=("Consolas", 10, "bold"), bg="#1a1a1a", fg="#00ff41",
                                  bd=2, relief=tk.GROOVE)
        log_frame.pack(padx=10, pady=5, fill=tk.BOTH, expand=True)

        self.log_text = scrolledtext.ScrolledText(log_frame, font=("Consolas", 9),
                                                  bg="#0d0d0d", fg="#00ff41", wrap=tk.WORD)
        self.log_text.pack(padx=5, pady=5, fill=tk.BOTH, expand=True)

        self.status_bar = tk.Label(self.root, text="✓ Готов | Админ: ОК",
                                   font=("Consolas", 9, "bold"),
                                   bg="#0d0d0d", fg="#00ff41", anchor=tk.W,
                                   relief=tk.SUNKEN)
        self.status_bar.pack(fill=tk.X, side=tk.BOTTOM)

        self._log_ui("=" * 80)
        self._log_ui("NuffSpoofer v2.1 — сравнение БЫЛО → СТАЛО + бэкап-онли")
        self._log_ui("=" * 80)

    # ---------- обновление панелей ----------

    def load_current_hwid(self):
        info = self.spoofer.get_current_hwid_info()
        self.hwid_info_text.config(state=tk.NORMAL)
        self.hwid_info_text.delete(1.0, tk.END)
        text = (f"Machine GUID: {info.get('MachineGuid', 'N/A')}\n"
                f"Product ID:   {info.get('ProductId', 'N/A')}\n"
                f"System:       {info.get('SystemProduct', 'N/A')}")
        self.hwid_info_text.insert(1.0, text)
        self.hwid_info_text.config(state=tk.DISABLED)

    def refresh_comparison(self):
        for iid in self.compare_tree.get_children():
            self.compare_tree.delete(iid)

        rows = self.spoofer.get_comparison()
        for label, old, cur in rows:
            tag = "changed" if old != cur and old != "—" else ""
            self.compare_tree.insert("", tk.END, values=(label, old, cur), tags=(tag,))

        self.compare_tree.tag_configure("changed", foreground="#ffaa00")

    # ---------- действия ----------

    def _set_buttons(self, state):
        st = tk.NORMAL if state else tk.DISABLED
        for b in (self.spoof_btn, self.restore_btn, self.backup_btn, self.refresh_btn):
            b.config(state=st)

    def run_spoof(self):
        if not messagebox.askyesno("Подтверждение",
                                   "Подменить HWID?\n\nБудет создан полный бэкап.\n"
                                   "После подмены желательна перезагрузка."):
            return
        self._set_buttons(False)
        self.status_bar.config(text="⏳ Подмена HWID...", fg="#ffaa00")

        def worker():
            options = {
                "machine_guid": self.opt_machine_guid.get(),
                "hwid_profile": self.opt_hwid_profile.get(),
                "system_info": self.opt_system_info.get(),
                "mac_addresses": self.opt_mac.get(),
                "disk_serials": self.opt_disk.get(),
                "smbios": self.opt_smbios.get(),
                "clean_anticheat": self.opt_clean_ac.get(),
                "clean_traces": self.opt_clean_traces.get(),
            }
            success = self.spoofer.spoof_full(options)
            self.root.after(0, lambda: self._after_spoof(success))

        threading.Thread(target=worker, daemon=True).start()

    def _after_spoof(self, success):
        self._set_buttons(True)
        self.load_current_hwid()
        self.refresh_comparison()
        if success:
            self.status_bar.config(text="✓ Подмена завершена", fg="#00ff41")
            messagebox.showinfo("Готово", "HWID подменён.\nРекомендуется перезагрузка.")
        else:
            self.status_bar.config(text="✗ Ошибка подмены", fg="#ff0000")
            messagebox.showerror("Ошибка", "Смотри лог.")

    def run_restore(self):
        if not messagebox.askyesno("Подтверждение",
                                   "Восстановить HWID из бэкапа?\n\n"
                                   "Будут возвращены значения и удалённые ключи."):
            return
        self._set_buttons(False)
        self.status_bar.config(text="⏳ Восстановление...", fg="#ffaa00")

        def worker():
            success = self.spoofer.restore()
            self.root.after(0, lambda: self._after_restore(success))

        threading.Thread(target=worker, daemon=True).start()

    def _after_restore(self, success):
        self._set_buttons(True)
        self.load_current_hwid()
        self.refresh_comparison()
        if success:
            self.status_bar.config(text="✓ Восстановлено", fg="#00ff41")
            messagebox.showinfo("Готово", "HWID восстановлен из бэкапа.")
        else:
            self.status_bar.config(text="✗ Ошибка восстановления", fg="#ff0000")
            messagebox.showerror("Ошибка", "Бэкап пуст или повреждён. Смотри лог.")

    def run_backup_only(self):
        if not messagebox.askyesno("Подтверждение",
                                   "Сохранить текущее состояние HWID в бэкап?\n\n"
                                   "Изменения НЕ будут вноситься."):
            return
        self._set_buttons(False)
        self.status_bar.config(text="⏳ Сохранение состояния...", fg="#ffaa00")

        def worker():
            success = self.spoofer.backup_only()
            self.root.after(0, lambda: self._after_backup_only(success))

        threading.Thread(target=worker, daemon=True).start()

    def _after_backup_only(self, success):
        self._set_buttons(True)
        self.refresh_comparison()
        if success:
            self.status_bar.config(text="✓ Состояние сохранено", fg="#00ff41")
            messagebox.showinfo("Готово", "Текущее состояние сохранено в бэкап.\n"
                                          "Изменения не вносились.")
        else:
            self.status_bar.config(text="✗ Нечего сохранять", fg="#ff0000")
            messagebox.showwarning("Пусто", "Цели не найдены или бэкап не записан.")


# ============================================================
# ТОЧКА ВХОДА
# ============================================================

def main():
    request_admin()
    root = tk.Tk()
    HWIDSpooferGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
