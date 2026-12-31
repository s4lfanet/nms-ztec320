"""
Telnet client and CLI collector for ZTE C320 OLT.
- Uses raw socket for Telnet (telnetlib removed in Python 3.13+)
- Contains: SimpleTelnet class, TelnetCollector class
"""
from onu_index import compute_onu_index
import re
import socket
import logging
import asyncio
from datetime import datetime

from snmp_core import (
    detect_vendor_from_sn,
    detect_model_from_sn,
    decode_rx_power,
    decode_oper_state,
    decode_dereg_reason,
    decode_distance,
    format_uptime,
    parse_serial,
    parse_pon_index,
    OID_OPER_STATE,
    OID_RX_POWER,
    OID_TX_POWER,
    OID_OLT_RX,
    OID_ONU_SERIAL,
    BOARD1_BASE,
    BOARD2_BASE,
    PON_INCREMENT,
)
from cli_sanitize import CliValidationError, sanitize_cli_text, sanitize_cli_dict

logger = logging.getLogger(__name__)

_SECRET_CMD_RE = re.compile(r'((?:password|passwd|secret)\s+)\S+', re.IGNORECASE)


_PROMPT_RE = re.compile(rb'\n[^\s#]+#$')


def _dedupe_vlan_rows(rows):
    """Buang baris VLAN dengan ID sama (urutan pertama dipertahankan).
    ZTE menolak dua service-port ber-user-vlan sama pada satu ONU (%Code 66669: service para conflicted)."""
    seen, out = set(), []
    for r in rows:
        vid = str(r.get('vlan', r) if isinstance(r, dict) else r).strip()
        if vid in seen:
            logger.warning(f"VLAN {vid} dobel pada satu ONU — baris duplikat dilewati (service-port ber-VLAN sama ditolak OLT)")
            continue
        seen.add(vid)
        out.append(r)
    return out


def _mask_cli_secrets(cmd):
    """Redact password/secret values from a CLI command string before logging
    (e.g. 'pppoe 1 nat enable user bob password hunter2' -> '... password ***')."""
    return _SECRET_CMD_RE.sub(r'\1***', cmd)


def _format_epon_mac(serial):
    """Format a MAC address for ZTE EPON CLI 'mac' keyword.
    ZTE C320 EPON CLI requires dotted format (7488.2a70.7346), not raw hex
    (74882A707346) or colon-separated (74:88:2A:70:73:46) — the OLT rejects
    other formats with '%Error 20202: Invalid input detected'.
    Passes through unrecognized formats unchanged."""
    if not serial:
        return serial
    hex_only = re.sub(r'[^0-9A-Fa-f]', '', serial)
    if len(hex_only) == 12:
        hex_only = hex_only.lower()
        return f'{hex_only[0:4]}.{hex_only[4:8]}.{hex_only[8:12]}'
    return serial


def _rate_to_mbps(value, unit):
    """Convert a rate value with unit (Bps/Kbps/Mbps/Gbps) to Mbps.
    ZTE 'Bps' unit is Bytes-per-second; Kbps/Mbps/Gbps are bits-per-second."""
    unit = (unit or '').lower()
    if unit == 'bps':
        return (value * 8) / 1_000_000  # Bytes/s -> bits/s -> Mbps
    elif unit == 'kbps':
        return value / 1_000
    elif unit == 'mbps':
        return value
    elif unit == 'gbps':
        return value * 1_000
    return 0.0


# ==================== TELNET CLIENT ====================

class SimpleTelnet:
    """Minimal Telnet client using raw sockets"""
    def __init__(self, host, port=23, timeout=15):
        self.host = host
        self.port = int(port)
        self.timeout = timeout
        self.sock = None
        self.buffer = b''

    def drain(self):
        """Discard any unconsumed bytes left over from a previous read_until()
        call — e.g. it matched its terminator on a '#'/'>' byte that appeared
        inside the command's own output rather than the real shell prompt,
        leaving the true rest of that response (including the real prompt)
        still sitting in the buffer. Left there, those bytes get silently
        prepended to whatever the NEXT command reads, corrupting it with a
        stale previous response. Call before writing each new command."""
        self.buffer = b''

    def connect(self):
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            self.sock.settimeout(self.timeout)
            return True
        except Exception as e:
            logger.error(f"Telnet connect {self.host}:{self.port} failed: {e}")
            return False

    def read_until(self, expected, timeout=None):
        if isinstance(expected, str):
            expected = expected.encode()
        timeout = timeout or self.timeout
        self.sock.settimeout(timeout)
        end_time = datetime.now().timestamp() + timeout
        while datetime.now().timestamp() < end_time:
            if expected in self.buffer:
                idx = self.buffer.index(expected)
                result = self.buffer[:idx + len(expected)]
                self.buffer = self.buffer[idx + len(expected):]
                return result
            try:
                data = self.sock.recv(4096)
                if not data: break
                self.buffer += self._handle_iac(data)
            except socket.timeout:
                break
            except Exception:
                break
        result = self.buffer
        self.buffer = b''
        return result

    def read_until_idle(self, idle_timeout=2.0, max_timeout=60.0):
        """Read all available data until the connection goes idle (no new
        data received for idle_timeout seconds) or max_timeout is reached.

        Use this for long outputs like 'show running-config' whose content
        may contain '#' bytes (e.g. WiFi passwords such as 'mypass#') that
        would prematurely terminate read_until(b'#'), silently truncating
        the output and losing every config section after the first '#' in
        the content. Returns all accumulated bytes (including any data left
        in the buffer from a prior read_until call)."""
        import time as _time
        end_time = _time.monotonic() + max_timeout
        result = bytearray()
        # Include any buffered data first
        result += self.buffer
        self.buffer = b''
        while _time.monotonic() < end_time:
            self.sock.settimeout(idle_timeout)
            try:
                data = self.sock.recv(8192)
                if not data:
                    break
                result += self._handle_iac(data)
            except socket.timeout:
                break
            except Exception:
                break
        return bytes(result)

    def write(self, data):
        if isinstance(data, str):
            data = data.encode()
        # A single write() must be exactly one CLI line. Strip any embedded
        # CR/LF/control bytes from the body first so a value concatenated into
        # a command string upstream (e.g. an ONU name/description field) can't
        # inject additional CLI commands into an already-privileged session.
        trailing_nl = data.endswith(b'\n')
        body = data[:-1] if trailing_nl else data
        body = re.sub(rb'[\r\n\x00-\x1f]', b'', body)
        # Telnet protocol requires \r\n (CR+LF) for line endings
        data = body + b'\r\n' if trailing_nl else body
        try:
            self.sock.sendall(data)
        except Exception as e:
            logger.error(f"Telnet write failed: {e}")

    def close(self):
        try:
            if self.sock: self.sock.close()
        except: pass
        self.sock = None

    def _handle_iac(self, data):
        result = bytearray()
        i = 0
        while i < len(data):
            if data[i] == 0xFF and i + 1 < len(data):
                cmd = data[i + 1]
                if cmd in (0xFB, 0xFC, 0xFD, 0xFE):
                    if i + 2 < len(data):
                        option = data[i + 2]
                        if cmd in (0xFB, 0xFD):
                            reply = bytes([0xFF, 0xFE if cmd == 0xFD else 0xFC, option])
                            try: self.sock.sendall(reply)
                            except: pass
                        i += 3; continue
                elif cmd == 0xFA:
                    i += 2
                    while i < len(data) and not (data[i] == 0xFF and i + 1 < len(data) and data[i + 1] == 0xF0):
                        i += 1
                    i += 2; continue
                elif cmd in (0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF7, 0xF8, 0xF9, 0xFA):
                    i += 2; continue
                elif cmd == 0xFF:
                    result.append(0xFF); i += 2; continue
                else:
                    i += 2; continue
            result.append(data[i]); i += 1
        return bytes(result)


class SimpleSSH:
    """SSH client wrapper with same interface as SimpleTelnet.
    Uses paramiko with legacy algorithm support for ZTE OLTs (ZTE_SSH.1.0).
    Provides: connect(), read_until(), write(), close(), recv_ready()."""
    
    # Legacy algorithms needed for ZTE OLT SSH (ZTE_SSH.1.0)
    # Only patch once — multiple patches are harmless but wasteful
    _patched = False
    
    @classmethod
    def _patch_legacy_algorithms(cls):
        if cls._patched:
            return
        import paramiko
        # ZTE OLT offers ssh-rsa, ssh-dss host keys; group14-sha256 kex
        # Paramiko 3.5+ removed ssh-rsa from preferred lists
        paramiko.Transport._preferred_keys = (
            'ssh-rsa', 'ssh-dss',
            'ssh-ed25519',
            'ecdsa-sha2-nistp256', 'ecdsa-sha2-nistp384', 'ecdsa-sha2-nistp521',
            'rsa-sha2-512', 'rsa-sha2-256',
        )
        paramiko.Transport._preferred_pubkeys = paramiko.Transport._preferred_keys
        # Prioritize group14-sha256 (ZTE supports it) over group16-sha512
        # which causes session drop during kex negotiation with ZTE_SSH.1.0
        paramiko.Transport._preferred_kex = (
            'diffie-hellman-group14-sha256',
            'diffie-hellman-group16-sha512',
            'diffie-hellman-group-exchange-sha256',
            'ecdh-sha2-nistp256',
            'ecdh-sha2-nistp384',
            'ecdh-sha2-nistp521',
        )
        cls._patched = True
    
    def __init__(self, host, port=22, timeout=15):
        self.host = host
        self.port = int(port)
        self.timeout = timeout
        self.client = None
        self.shell = None
        self.buffer = b''

    def drain(self):
        """See SimpleTelnet.drain() — same leftover-buffer hazard applies
        here (read_until() can match its terminator inside a response's own
        content, leaving the true rest of that response buffered to corrupt
        the next command's read)."""
        self.buffer = b''

    def connect(self):
        try:
            import paramiko
            import time as _time
            self._patch_legacy_algorithms()
            self.client = paramiko.SSHClient()
            self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            self.client.connect(
                self.host, port=self.port,
                username=self._username, password=self._password,
                timeout=self.timeout, look_for_keys=False, allow_agent=False
            )
            self.shell = self.client.invoke_shell()
            _time.sleep(1)  # Wait for shell to initialize (ZTE sends banner)
            return True
        except Exception as e:
            logger.error(f"SSH connect {self.host}:{self.port} failed: {e}")
            return False
    
    def set_credentials(self, username, password):
        self._username = username
        self._password = password
    
    def recv_ready(self):
        return self.shell.recv_ready() if self.shell else False
    
    def read_until(self, expected, timeout=None):
        if isinstance(expected, str):
            expected = expected.encode()
        timeout = timeout or self.timeout
        import time as _time
        end_time = _time.monotonic() + timeout
        while _time.monotonic() < end_time:
            if expected in self.buffer:
                idx = self.buffer.index(expected)
                result = self.buffer[:idx + len(expected)]
                self.buffer = self.buffer[idx + len(expected):]
                return result
            if self.shell and self.shell.recv_ready():
                data = self.shell.recv(4096)
                if not data:
                    break
                self.buffer += data
            else:
                _time.sleep(0.05)
        result = self.buffer
        self.buffer = b''
        return result

    def read_until_idle(self, idle_timeout=2.0, max_timeout=60.0):
        """Read all available data until the connection goes idle (no new
        data received for idle_timeout seconds) or max_timeout is reached.
        See SimpleTelnet.read_until_idle for rationale (long outputs whose
        content contains '#' bytes such as WiFi passwords)."""
        import time as _time
        end_time = _time.monotonic() + max_timeout
        result = bytearray()
        result += self.buffer
        self.buffer = b''
        last_data = _time.monotonic()
        while _time.monotonic() < end_time:
            if self.shell and self.shell.recv_ready():
                data = self.shell.recv(8192)
                if not data:
                    break
                result += data
                last_data = _time.monotonic()
            else:
                _time.sleep(0.1)
                if _time.monotonic() - last_data >= idle_timeout:
                    break
        return bytes(result)

    def write(self, data):
        if isinstance(data, str):
            data = data.encode()
        # A single write() must be exactly one CLI line. Strip any embedded
        # CR/LF/control bytes from the body first so a value concatenated into
        # a command string upstream (e.g. an ONU name/description field) can't
        # inject additional CLI commands into an already-privileged session.
        if data.endswith(b'\r\n'):
            body, trailing_nl = data[:-2], True
        elif data.endswith(b'\n'):
            body, trailing_nl = data[:-1], True
        else:
            body, trailing_nl = data, False
        body = re.sub(rb'[\r\n\x00-\x1f]', b'', body)
        # SSH uses \n (LF), not \r\n (CR+LF) like Telnet
        data = body + b'\n' if trailing_nl else body
        try:
            self.shell.send(data)
        except Exception as e:
            logger.error(f"SSH write failed: {e}")
    
    def close(self):
        try:
            if self.shell: self.shell.close()
        except: pass
        try:
            if self.client: self.client.close()
        except: pass
        self.shell = None
        self.client = None


class TelnetCollector:
    """CLI Collector for ZTE OLT (C300/C320 via Telnet).
    Same CLI commands work on both models."""
    def __init__(self, ip, username, password, port=23, use_ssh=False,
                 snmp_community='public', snmp_port=161):
        self.ip = ip
        self.username = username
        self.password = password
        self.port = int(port)
        self.use_ssh = use_ssh
        self.snmp_community = snmp_community
        self.snmp_port = int(snmp_port) if snmp_port else 161

    def _connect(self):
        if self.use_ssh:
            return self._connect_ssh()
        return self._connect_telnet()

    def _connect_ssh(self):
        ssh = SimpleSSH(self.ip, self.port, timeout=15)
        ssh.set_credentials(self.username, self.password)
        if not ssh.connect(): return None
        try:
            # SSH shell opens directly at CLI prompt (no Username/Password prompt)
            # Read until we get '#' or '>' prompt
            login_resp = ssh.read_until(b'#', timeout=15)
            login_text = login_resp.decode('utf-8', errors='replace')

            # Check for login failure
            if 'Error' in login_text or 'incorrect' in login_text.lower():
                logger.warning(f"SSH login {self.ip} failed: {login_text.strip()[:100]}")
                ssh.close()
                return None

            # Some OLTs use '>' instead of '#' for user mode
            if b'#' not in login_resp and b'>' not in login_resp:
                extra = ssh.read_until(b'>', timeout=5)
                login_text += extra.decode('utf-8', errors='replace')
                if b'>' not in extra and b'#' not in extra:
                    logger.warning(f"SSH {self.ip}: no prompt after login: {login_text.strip()[:100]}")
                    ssh.close()
                    return None

            # Try terminal length 0 (ZTE/Cisco style)
            try:
                ssh.write('terminal length 0\n')
                ssh.read_until(b'#', timeout=3)
            except Exception:
                pass
            return ssh
        except Exception as e:
            logger.error(f"SSH login {self.ip} failed: {e}")
            try: ssh.close()
            except: pass
            return None

    def _connect_telnet(self):
        tn = SimpleTelnet(self.ip, self.port, timeout=15)
        if not tn.connect(): return None
        try:
            # Read until Username prompt
            banner = tn.read_until(b'Username:', timeout=15)
            if b'Username:' not in banner:
                # Maybe already at prompt or different login flow
                tn.write('\n')
                banner = tn.read_until(b'Username:', timeout=5)
            tn.write(self.username + '\n')

            # Read until Password prompt
            resp = tn.read_until(b'Password:', timeout=10)
            if b'Password:' not in resp:
                logger.warning(f"Telnet {self.ip}: no Password prompt after username")
                tn.close()
                return None
            tn.write(self.password + '\n')

            # Read response after password — accept either '#' or '>' prompt immediately
            login_resp = b''
            end_time = datetime.now().timestamp() + 10
            while datetime.now().timestamp() < end_time:
                if b'#' in tn.buffer or b'>' in tn.buffer or b'Username:' in tn.buffer:
                    login_resp += tn.buffer
                    tn.buffer = b''
                    break
                try:
                    tn.sock.settimeout(1.5)
                    chunk = tn.sock.recv(4096)
                    if not chunk:
                        break
                    login_resp += tn._handle_iac(chunk)
                    if b'#' in login_resp or b'>' in login_resp or b'Username:' in login_resp:
                        break
                except socket.timeout:
                    if b'#' in login_resp or b'>' in login_resp:
                        break
                except Exception:
                    break
            login_text = login_resp.decode('utf-8', errors='replace')

            # Check for login failure
            if 'Error' in login_text or 'Username:' in login_text or 'incorrect' in login_text.lower() or 'fail' in login_text.lower():
                logger.warning(f"Telnet login {self.ip} failed: {login_text.strip()[:100]}")
                tn.close()
                return None

            if b'#' not in login_resp and b'>' not in login_resp:
                logger.warning(f"Telnet {self.ip}: no prompt after login: {login_text.strip()[:100]}")
                tn.close()
                return None

            # If logged into user mode ('>', e.g. HiOSO 'EPON>'), elevate with 'enable'
            if b'>' in login_resp and b'#' not in login_resp:
                try:
                    tn.write('enable\n')
                    tn.read_until(b'#', timeout=2)
                except Exception:
                    pass

            # Try terminal length 0 (ZTE/Cisco style)
            try:
                tn.write('terminal length 0\n')
                tn.read_until(b'#', timeout=1.5)
            except Exception:
                pass
            return tn
        except Exception as e:
            logger.error(f"Telnet login {self.ip} failed: {e}")
            try: tn.close()
            except: pass
            return None

    def _send_command(self, tn, command, timeout=15):
        # Drain any bytes left over from a previous command's response before
        # sending this one — read_until() below can match '#'/'>' inside a
        # response's own content instead of the real shell prompt, leaving
        # that response's true tail (and the real prompt) still buffered.
        # Without this, those stale bytes get silently prepended to THIS
        # command's output, returning a mix of two different commands'
        # responses (confirmed live: a `show ... veip` reply leaking into
        # the following `show ... ip-host` command's result).
        if hasattr(tn, 'drain'):
            tn.drain()
        tn.write(command + '\n')
        raw = tn.read_until(b'#', timeout=timeout)
        # Isi running-config boleh memuat '#' (mis. sandi WiFi): baca terus sampai
        # '#' itu benar-benar prompt, yaitu satu kata di baris terakhir.
        if command.startswith('show running-config'):
            while raw.endswith(b'#') and not _PROMPT_RE.search(raw):
                more = tn.read_until(b'#', timeout=timeout)
                if not more:
                    break
                raw += more
        output = raw.decode('utf-8', errors='replace')
        # If no '#' found, try reading for '>' prompt
        if '#' not in output:
            try:
                output += tn.read_until(b'>', timeout=5).decode('utf-8', errors='replace')
            except Exception:
                pass
        output = output.replace('\r\n', '\n').replace('\r', '')
        lines = output.split('\n')
        if lines: lines = lines[1:]
        if lines and (lines[-1].strip().endswith('#') or lines[-1].strip().endswith('>')): lines = lines[:-1]
        return '\n'.join(lines)

    def _send_command_idle(self, tn, command, idle_timeout=2.0, max_timeout=60.0):
        """Send a command and read the FULL response by waiting until the
        connection goes idle (no data for idle_timeout seconds) instead of
        stopping at the first '#' byte.

        Use this for long outputs like 'show running-config' whose content
        may contain '#' bytes (e.g. WiFi passwords such as 'mypass#') that
        would prematurely terminate the normal read_until(b'#') used by
        _send_command — silently truncating the output and losing every
        config section after the first '#' in the content. This was the
        root cause of missing pon-onu-mng sections for ONUs whose config
        block appeared after a '#'-containing WiFi password in the full
        running-config output."""
        if hasattr(tn, 'drain'):
            tn.drain()
        tn.write(command + '\n')
        output = tn.read_until_idle(idle_timeout=idle_timeout, max_timeout=max_timeout).decode('utf-8', errors='replace')
        output = output.replace('\r\n', '\n').replace('\r', '')
        lines = output.split('\n')
        if lines: lines = lines[1:]  # strip echoed command line
        # strip trailing prompt line (ends with # or >)
        if lines and (lines[-1].strip().endswith('#') or lines[-1].strip().endswith('>')):
            lines = lines[:-1]
        return '\n'.join(lines)

    def _send_cmd_check(self, tn, command, timeout=15):
        """Send command and check for CLI errors. Returns (output, error_msg)."""
        output = self._send_command(tn, command, timeout=timeout)
        if not output:
            return output, None
        low = output.lower().strip()
        if '%error' in low or '% invalid' in low or '%code' in low or 'incomplete command' in low or 'ambiguous command' in low or 'return error' in low:
            return output, output.strip()[:120]
        return output, None

    def collect_chassis_info(self):
        info = {'temperature': None, 'fans': [], 'cards': []}
        tn = self._connect()
        if not tn: return info
        try:
            output = self._send_command(tn, 'show card')
            info['cards'] = self._parse_show_card(output)
            fan_output = self._send_command(tn, 'show fan')
            info['fans'] = self._parse_show_fan(fan_output)
            temp_match = re.search(r'Environment Temperature\s*:\s*(\d+)', fan_output)
            if temp_match: info['temperature'] = int(temp_match.group(1))
            if not info['temperature']:
                temp_match2 = re.search(r'(\d+)\s*\u00b0?C', output)
                if temp_match2: info['temperature'] = int(temp_match2.group(1))
            # Per-slot CPU%/Mem% — 'show process' is the only C320 command
            # that exposes them (no 'show performance cpu' on this firmware).
            proc_stats = self._parse_show_process(
                self._send_command(tn, 'show process', timeout=15))
            for card in info['cards']:
                p = proc_stats.get(card['slot'])
                if p:
                    card['cpu'] = p['cpu']
                    card['memory'] = p['mem']
                    card['memory_total'] = p['mem_mb']
            tn.write('exit\n'); tn.close()
        except Exception as e:
            logger.error(f"Chassis info failed: {e}")
            try: tn.close()
            except: pass
        return info

    def enrich_onus_via_telnet(self, onus_list):
        """Enrich ONU list with actual type, SN, name from Telnet CLI.
        Only enriches GPON ONUs — EPON ONUs are enriched separately in _collect_epon_onus."""
        if not onus_list: return onus_list

        # Skip EPON ONUs — they don't support gpon CLI commands
        epon_onus = [o for o in onus_list if o.get('card_type') == 'epon']
        gpon_onus = [o for o in onus_list if o.get('card_type') != 'epon']
        if not gpon_onus:
            return onus_list

        port_groups = {}
        for onu in gpon_onus:
            key = (onu['frame'], onu['slot'], onu['port'])
            if key not in port_groups: port_groups[key] = []
            port_groups[key].append(onu)

        logger.info(f"CLI enrichment: {len(onus_list)} ONUs across {len(port_groups)} ports")
        tn = self._connect()
        if not tn:
            logger.warning("CLI enrichment failed: could not connect")
            return onus_list

        try:
            # Step 1: Bulk SN from baseinfo per port
            for (frame, slot, port), port_onus in port_groups.items():
                cmd = f'show gpon onu baseinfo gpon-olt_{frame}/{slot}/{port}'
                try:
                    output = self._send_command(tn, cmd, timeout=15)
                    sn_map = {}
                    for line in output.split('\n'):
                        line = line.strip()
                        if 'gpon-onu_' not in line: continue
                        onu_match = re.search(r'gpon-onu_\d+/\d+/(\d+):(\d+)', line)
                        if onu_match:
                            onu_id = int(onu_match.group(2))
                            sn_match = re.search(r'SN:([A-Za-z0-9]+)', line)
                            if sn_match: sn_map[onu_id] = sn_match.group(1)
                    for onu in port_onus:
                        if onu['onu_id'] in sn_map and sn_map[onu['onu_id']]:
                            onu['serial_number'] = sn_map[onu['onu_id']]
                except Exception as e:
                    logger.debug(f"baseinfo {frame}/{slot}/{port}: {e}")

            # Step 2: Get name, description from detail-info
            for (frame, slot, port), port_onus in port_groups.items():
                for onu in port_onus[:128]:
                    cmd = f'show gpon onu detail-info gpon-onu_{frame}/{slot}/{port}:{onu["onu_id"]}'
                    try:
                        output = self._send_command(tn, cmd, timeout=8)
                        for line in output.split('\n'):
                            line = line.strip()
                            if line.startswith('Name:') and not onu.get('name'):
                                n = line.split(':', 1)[1].strip()
                                if n: onu['name'] = n
                            elif line.startswith('Description:') and not onu.get('description'):
                                d = line.split(':', 1)[1].strip()
                                if d: onu['description'] = d
                            elif line.startswith('Serial number:') and not onu.get('serial_number'):
                                s = line.split(':', 1)[1].strip()
                                if s: onu['serial_number'] = s
                            elif 'ONU Distance:' in line:
                                dm = re.search(r'(\d+)', line)
                                if dm: onu['distance'] = int(dm.group(1))
                    except Exception as e:
                        logger.debug(f"detail {frame}/{slot}/{port}:{onu['onu_id']}: {e}")

            # Step 2b: Get ONU hardware model via 'show gpon remote-onu equip'
            # Uses OMCI to read Equipment ID directly from ONU — works on V2.1.0+
            # Offline ONUs won't respond; errors are caught silently
            _bad_models = {'', 'n/a', 'none', 'unknown', 'null', '-', 'not set', 'all', 'czte',
                           'zte', 'huawei', 'fiberhome', 'alcatel-lucent', 'eci', 'hsgq', 'raisecom',
                           'bdcom', 'c-data', 'vsol', 'dasan'}
            for (frame, slot, port), port_onus in port_groups.items():
                for onu in port_onus[:128]:
                    cmd = f'show gpon remote-onu equip gpon-onu_{frame}/{slot}/{port}:{onu["onu_id"]}'
                    try:
                        output = self._send_command(tn, cmd, timeout=10)
                        if '%Error' in output or 'Invalid' in output:
                            continue
                        for line in output.split('\n'):
                            line = line.strip()
                            if (line.startswith('Equipment ID:') or line.startswith('Model:')) and ':' in line:
                                val = line.split(':', 1)[1].strip()
                                if val.lower() not in _bad_models:
                                    onu['actual_type'] = val
                                    break
                    except Exception as e:
                        logger.debug(f"remote-onu equip {frame}/{slot}/{port}:{onu['onu_id']}: {e}")

            # Step 2c: Get OLT RX power via 'show pon power attenuation' (accurate source)
            # SNMP OID .18 gives wrong values on ZTE C320 V2.1.0 — Telnet is ground truth
            # (verified: Telnet matches rConfig 'Get Status' values exactly)
            for (frame, slot, port), port_onus in port_groups.items():
                for onu in port_onus[:128]:
                    iface_pw = f'gpon-onu_{frame}/{slot}/{port}:{onu["onu_id"]}'
                    try:
                        pw_out = self._send_command(tn, f'show pon power attenuation {iface_pw}', timeout=8)
                        if pw_out and '%Error' not in pw_out and 'Invalid' not in pw_out and 'Incomplete' not in pw_out:
                            for line in pw_out.split('\n'):
                                ls = line.strip()
                                ll = ls.lower()
                                if ll.startswith('up'):
                                    rx_m = re.search(r'Rx\s*:\s*([-]?\d+\.?\d*)', ls)
                                    tx_m = re.search(r'Tx\s*:\s*([-]?\d+\.?\d*)', ls)
                                    if rx_m: onu['rx_power'] = float(rx_m.group(1))    # OLT RX upstream
                                    if tx_m: onu['tx_power'] = float(tx_m.group(1))    # ONU TX upstream
                                elif ll.startswith('down'):
                                    rx_m = re.search(r'Rx\s*:\s*([-]?\d+\.?\d*)', ls)
                                    if rx_m: onu['onu_rx_power'] = float(rx_m.group(1)) # ONU RX downstream
                    except Exception as e:
                        logger.debug(f"power attenuation {iface_pw}: {e}")

            # Step 2d: Get PPPoE username from global running-config pon-onu-mng sections
            try:
                global_cfg = self._send_command_idle(tn, 'show running-config')
                if global_cfg and '%Error' not in global_cfg:
                    current_iface = None
                    for line in global_cfg.split('\n'):
                        ls = line.strip()
                        if ls.startswith('pon-onu-mng gpon-onu_'):
                            m = re.match(r'pon-onu-mng gpon-onu_(\d+)/(\d+)/(\d+):(\d+)', ls)
                            if m:
                                current_iface = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
                            else:
                                current_iface = None
                        elif ls == '!' or ls.startswith('interface ') or ls.startswith('pon-onu-mng '):
                            current_iface = None
                        elif current_iface and ls.startswith('pppoe ') and ' user ' in ls and ' password ' in ls:
                            m = re.match(r'pppoe\s+\d+\s+nat\s+\S+\s+user\s+(\S+)\s+password\s+(\S+)', ls)
                            if m:
                                f, s, p, oid = current_iface
                                for onu in onus_list:
                                    if (onu.get('frame') == f and onu.get('slot') == s and
                                        onu.get('port') == p and onu.get('onu_id') == oid):
                                        onu['pppoe'] = m.group(1)
                                        break
            except Exception as e:
                logger.debug(f"global running-config pppoe parse: {e}")

            # Step 3: Fallback — use vendor name from SN prefix when model still unavailable
            for onu in onus_list:
                sn = onu.get('serial_number', '')
                if not onu.get('actual_type') and sn:
                    vendor = detect_vendor_from_sn(sn)
                    if vendor and vendor != 'Unknown':
                        onu['actual_type'] = vendor

            tn.write('exit\n'); tn.close()
        except Exception as e:
            logger.error(f"CLI enrichment failed: {e}")
            try: tn.close()
            except: pass

        return onus_list

    def get_onu_live_data(self, frame, slot, port, onu_id, is_epon=False):
        """
        Fetch live ONU data from OLT via Telnet in a single session.
        Returns dict with: detail, equip, running_config, raw_config, error
        For EPON ONUs, only running-config is available (no detail-info/equip).
        """
        result = {
            'detail': {}, 'equip': {}, 'running_config': {},
            'raw_config': '', 'error': None
        }
        prefix = 'epon-onu' if is_epon else 'gpon-onu'
        onu_iface = f'{prefix}_{frame}/{slot}/{port}:{onu_id}'
        tn = self._connect()
        if not tn:
            result['error'] = 'Telnet connection failed'
            return result

        try:
            import re as _re

            if is_epon:
                # EPON: running-config + power attenuation
                raw_cfg = self._send_command(tn, f'show running-config interface {onu_iface}', timeout=12)
                result['raw_config'] = raw_cfg.strip()
                # Parse service-ports from running-config
                svcports = []
                for line in raw_cfg.split('\n'):
                    ls = line.strip()
                    if ls.startswith('service-port '):
                        parts = ls.split()
                        sp = {'id': '', 'vport': '', 'user_vlan': '', 'vlan': ''}
                        if len(parts) > 1: sp['id'] = parts[1]
                        for i2, p in enumerate(parts):
                            if p == 'vport' and i2+1 < len(parts): sp['vport'] = parts[i2+1]
                            elif p == 'user-vlan' and i2+1 < len(parts): sp['user_vlan'] = parts[i2+1]
                            elif p == 'vlan' and i2+1 < len(parts) and (i2 == 0 or parts[i2-1] != 'user-vlan'):
                                sp['vlan'] = parts[i2+1]
                        svcports.append(sp)
                result['running_config'] = {'tconts': [], 'gemports': [], 'service_ports': svcports}
                # Power attenuation
                try:
                    opt_out = self._send_command(tn, f'show pon power attenuation {onu_iface}', timeout=10)
                    if opt_out and 'Error' not in opt_out and 'Incomplete' not in opt_out:
                        optical = {}
                        for line in opt_out.split('\n'):
                            ls = line.strip()
                            ll = ls.lower()
                            if ll.startswith('up'):
                                rx_m = _re.search(r'Rx\s*:\s*([-]?\d+\.?\d*)', ls)
                                tx_m = _re.search(r'Tx\s*:\s*([-]?\d+\.?\d*)', ls)
                                if rx_m: optical['olt_rx'] = float(rx_m.group(1))
                                if tx_m: optical['onu_tx'] = float(tx_m.group(1))
                            elif ll.startswith('down'):
                                rx_m = _re.search(r'Rx\s*:\s*([-]?\d+\.?\d*)', ls)
                                tx_m = _re.search(r'Tx\s*:\s*([-]?\d+\.?\d*)', ls)
                                if rx_m: optical['onu_rx'] = float(rx_m.group(1))
                                if tx_m: optical['olt_tx'] = float(tx_m.group(1))
                        if optical:
                            result['detail']['optical'] = optical
                except Exception:
                    pass
                tn.write('exit\n'); tn.close()
                return result

            # GPON path (unchanged)
            # 1. show gpon onu detail-info
            raw_detail = self._send_command(tn, f'show gpon onu detail-info {onu_iface}', timeout=10)
            d = {}
            history = []
            in_history = False
            for line in raw_detail.split('\n'):
                line_s = line.strip()
                if '------' in line_s:
                    in_history = True
                    continue
                if in_history and line_s:
                    parts = line_s.split()
                    if len(parts) >= 1 and parts[0].isdigit():
                        idx2 = int(parts[0])
                        auth_time = offline_time = cause = ''
                        if len(parts) >= 3 and _re.match(r'\d{4}-\d{2}-\d{2}', parts[1]):
                            auth_time = f"{parts[1]} {parts[2]}"
                            if len(parts) >= 5 and _re.match(r'\d{4}-\d{2}-\d{2}', parts[3]):
                                offline_time = f"{parts[3]} {parts[4]}"
                                cause = parts[5] if len(parts) > 5 else ''
                        if auth_time and '0000-00-00' not in auth_time:
                            history.append({'idx': idx2, 'auth_time': auth_time,
                                'offline_time': '' if '0000-00-00' in offline_time else offline_time,
                                'cause': cause})
                elif ':' in line_s and not in_history:
                    k2, _, v2 = line_s.partition(':')
                    key = k2.strip().lower().replace(' ', '_')
                    d[key] = v2.strip()
            result['detail'] = d
            result['detail']['history'] = history

            # 2. show gpon remote-onu equip
            raw_equip = self._send_command(tn, f'show gpon remote-onu equip {onu_iface}', timeout=12)
            eq = {}
            if '%Error' not in raw_equip and 'Invalid' not in raw_equip:
                for line in raw_equip.split('\n'):
                    if ':' in line:
                        k3, _, v3 = line.partition(':')
                        eq[k3.strip().lower().replace(' ', '_')] = v3.strip()
            result['equip'] = eq

            # 3. show running-config interface
            raw_cfg = self._send_command(tn, f'show running-config interface {onu_iface}', timeout=12)
            result['raw_config'] = raw_cfg.strip()

            tconts = []
            gemports = []
            svcports = []
            for line in raw_cfg.split('\n'):
                ls = line.strip()
                if ls.startswith('tcont '):
                    parts = ls.split()
                    tconts.append({'id': parts[1] if len(parts) > 1 else '?',
                                   'profile': parts[3] if len(parts) > 3 else ''})
                elif ls.startswith('gemport '):
                    parts = ls.split()
                    gemports.append({'id': parts[1] if len(parts) > 1 else '?',
                                     'tcont': parts[3] if len(parts) > 3 else ''})
                elif ls.startswith('service-port '):
                    parts = ls.split()
                    sp = {'id': '', 'vport': '', 'user_vlan': '', 'vlan': ''}
                    if len(parts) > 1: sp['id'] = parts[1]
                    for i2, p in enumerate(parts):
                        if p == 'vport' and i2+1 < len(parts): sp['vport'] = parts[i2+1]
                        elif p == 'user-vlan' and i2+1 < len(parts): sp['user_vlan'] = parts[i2+1]
                        elif p == 'vlan' and i2+1 < len(parts) and (i2 == 0 or parts[i2-1] != 'user-vlan'):
                            sp['vlan'] = parts[i2+1]
                    svcports.append(sp)
            result['running_config'] = {
                'tconts': tconts, 'gemports': gemports, 'service_ports': svcports
            }
            tn.write('exit\n'); tn.close()
        except Exception as e:
            logger.error(f"get_onu_live_data {onu_iface}: {e}")
            result['error'] = str(e)
            try: tn.close()
            except: pass

        return result


    def reset_onu(self, frame, slot, port, onu_id, is_epon=False, serial_number=''):
        """Reboot/reset an ONU via CLI.

        ZTE ONUs: pon-onu-mng context + 'reboot' (OMCI reboot — ZTE ONUs respond to this).
        Non-ZTE ONUs (FiberHome, Huawei, etc.): shutdown + delay + no shutdown on interface
        (forces ONU re-registration — works for all ONU vendors since it's OLT-side).

        EPON uses epon-onu prefix, GPON uses gpon-onu prefix."""
        prefix = 'epon-onu' if is_epon else 'gpon-onu'
        iface = f'{prefix}_{frame}/{slot}/{port}:{onu_id}'

        # Detect ONU vendor from serial number prefix
        sn_upper = (serial_number or '').upper()
        is_zte = sn_upper.startswith('ZTE')
        method = 'omci' if is_zte else 'shutdown'
        logger.info(f"reset_onu: {iface} serial={serial_number} vendor={'ZTE' if is_zte else 'non-ZTE'} method={method}")

        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            self._send_command(tn, 'configure terminal', timeout=10)

            if is_zte:
                # ZTE ONU: use OMCI reboot via pon-onu-mng
                self._send_command(tn, f'pon-onu-mng {iface}', timeout=10)
                output, err = self._send_cmd_check(tn, 'reboot', timeout=20)
                # This OLT firmware prompts for interactive confirmation
                # before actually rebooting ("Confirm to reboot? [yes/no]:").
                # Without answering it, the ONU just sits there and the
                # command silently never takes effect — confirmed live: the
                # ONU stayed online while the code moved straight on to
                # 'exit', reporting success with no actual reboot.
                if 'confirm' in output.lower() and 'yes' in output.lower():
                    output, err = self._send_cmd_check(tn, 'yes', timeout=20)
                self._send_command(tn, 'exit', timeout=5)
            else:
                # Non-ZTE ONU (FiberHome, Huawei, etc.): shutdown + delay + no shutdown
                # This forces the ONU to go offline and re-register — effectively a reboot
                self._send_command(tn, f'interface {iface}', timeout=10)
                self._send_command(tn, 'shutdown', timeout=10)
                import time as _time
                _time.sleep(2)
                output, err = self._send_cmd_check(tn, 'no shutdown', timeout=10)
                self._send_command(tn, 'exit', timeout=5)

            self._send_command(tn, 'exit', timeout=5)
            self._send_command(tn, 'exit', timeout=5)
            tn.close()
            if err and 'ambiguous' not in err.lower():
                return False, f'CLI error: {err.strip()[:100]}'
            method_desc = 'OMCI reboot' if is_zte else 'shutdown/no-shutdown (non-ZTE fallback)'
            return True, f'ONU {iface} rebooted successfully ({method_desc})'
        except Exception as e:
            logger.error(f"reset_onu failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def deregister_onu(self, frame, slot, port, onu_id, is_epon=False):
        """Delete/deregister an ONU from OLT."""
        prefix = 'epon-onu' if is_epon else 'gpon-onu'
        iface = f'{prefix}_{frame}/{slot}/{port}:{onu_id}'
        olt_prefix = 'epon-olt' if is_epon else 'gpon-olt'
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            self._send_command(tn, 'enable', timeout=5)
            self._send_command(tn, 'configure terminal', timeout=10)
            # Enter PON interface context
            self._send_command(tn, f'interface {olt_prefix}_{frame}/{slot}/{port}', timeout=10)
            output, err = self._send_cmd_check(tn, f'no onu {onu_id}', timeout=15)
            logger.info(f"deregister_onu: 'no onu {onu_id}' for {iface}: err={err[:200] if err else 'none'}")
            if err and 'error' in err.lower():
                # Fallback: try 'delete gpon onu' from config context
                self._send_command(tn, 'exit', timeout=5)
                output2, err2 = self._send_cmd_check(tn, f'delete gpon onu {iface}', timeout=15)
                logger.info(f"deregister_onu: fallback 'delete gpon onu {iface}': err={err2[:200] if err2 else 'none'}")
                if not err2 or 'error' not in err2.lower():
                    err = None
                else:
                    err = err2
            self._send_command(tn, 'exit', timeout=5)
            self._send_command(tn, 'exit', timeout=5)
            tn.close()
            if err and 'error' in err.lower() and 'ambiguous' not in err.lower():
                return False, f'CLI error: {err.strip()[:100]}'
            return True, f'ONU {iface} deregistered successfully'
        except Exception as e:
            logger.error(f"deregister_onu failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def disable_onu(self, frame, slot, port, onu_id, is_epon=False):
        """Disable an ONU on the OLT (admin state down)"""
        prefix = 'epon-onu' if is_epon else 'gpon-onu'
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            self._send_command(tn, 'configure terminal')
            self._send_command(tn, f'interface {prefix}_{frame}/{slot}/{port}:{onu_id}')
            output, err = self._send_cmd_check(tn, 'shutdown')
            self._send_command(tn, 'exit')
            self._send_command(tn, 'exit')
            self._send_command(tn, 'exit')
            tn.close()
            if err:
                return False, f'CLI error: {err}'
            return True, f'ONU {frame}/{slot}/{port}:{onu_id} disabled'
        except Exception as e:
            logger.error(f"disable_onu failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def enable_onu(self, frame, slot, port, onu_id, is_epon=False):
        """Enable an ONU on the OLT (admin state up)"""
        prefix = 'epon-onu' if is_epon else 'gpon-onu'
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            self._send_command(tn, 'configure terminal')
            self._send_command(tn, f'interface {prefix}_{frame}/{slot}/{port}:{onu_id}')
            output, err = self._send_cmd_check(tn, 'no shutdown')
            self._send_command(tn, 'exit')
            self._send_command(tn, 'exit')
            self._send_command(tn, 'exit')
            tn.close()
            if err:
                return False, f'CLI error: {err}'
            return True, f'ONU {frame}/{slot}/{port}:{onu_id} enabled'
        except Exception as e:
            logger.error(f"enable_onu failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def clear_onu_config(self, frame, slot, port, onu_id, is_epon=False):
        """Clear ONU configuration (remove service-ports, tcont, gemport).

        IMPORTANT: Only removes service configuration, NOT the ONU itself.
        Does NOT send 'shutdown' — the ONU stays registered and online.
        """
        prefix = 'epon-onu' if is_epon else 'gpon-onu'
        iface = f'{prefix}_{frame}/{slot}/{port}:{onu_id}'
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            cfg = self._send_command(tn, f'show running-config interface {iface}', timeout=15)
            if not cfg or 'error' in cfg.lower():
                return False, 'Failed to read ONU running-config'

            self._send_command(tn, 'enable', timeout=5)
            self._send_command(tn, 'configure terminal', timeout=10)

            # Remove service-ports from global context (NOT under interface)
            for line in cfg.split('\n'):
                ls = line.strip()
                if ls.startswith('service-port '):
                    parts = ls.split()
                    svc_num = parts[1] if len(parts) > 1 else ''
                    if svc_num:
                        self._send_command(tn, f'no service-port {svc_num}', timeout=10)

            # Enter interface context to remove gemport/tcont
            self._send_command(tn, f'interface {iface}', timeout=10)

            # Remove gemports first (they depend on tcont)
            for line in cfg.split('\n'):
                ls = line.strip()
                if ls.startswith('gemport '):
                    parts = ls.split()
                    gem_id = parts[1] if len(parts) > 1 else ''
                    if gem_id:
                        self._send_command(tn, f'no gemport {gem_id}', timeout=10)

            # Remove tconts
            for line in cfg.split('\n'):
                ls = line.strip()
                if ls.startswith('tcont '):
                    parts = ls.split()
                    tcont_id = parts[1] if len(parts) > 1 else ''
                    if tcont_id:
                        self._send_command(tn, f'no tcont {tcont_id}', timeout=10)

            # DO NOT send 'shutdown' — ONU must stay online and registered
            self._send_command(tn, 'exit', timeout=5)
            self._send_command(tn, 'exit', timeout=5)
            self._send_command(tn, 'exit', timeout=5)
            tn.close()

            # Count what was cleared
            svc_count = sum(1 for line in cfg.split('\n') if line.strip().startswith('service-port '))
            gem_count = sum(1 for line in cfg.split('\n') if line.strip().startswith('gemport '))
            tcont_count = sum(1 for line in cfg.split('\n') if line.strip().startswith('tcont '))
            logger.info(f"clear_onu_config: {iface} — cleared {svc_count} service-port(s), {gem_count} gemport(s), {tcont_count} tcont(s)")
            return True, f'ONU {frame}/{slot}/{port}:{onu_id} config cleared — {svc_count} svc, {gem_count} gem, {tcont_count} tcont removed (ONU still registered)'
        except Exception as e:
            logger.error(f"clear_onu_config failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def restore_factory_onu(self, frame, slot, port, onu_id, is_epon=False):
        """Factory reset an ONU — clears OLT-side config (service-ports, tconts, gemports)
        AND resets ONU's internal OMCI config via 'restore factory'.
        ONU stays registered but all service config is wiped from both sides.
        Supports both GPON and EPON ONUs."""
        prefix = 'epon-onu' if is_epon else 'gpon-onu'
        iface = f'{prefix}_{frame}/{slot}/{port}:{onu_id}'
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            # Step 1: Read current running-config to find service-ports, tconts, gemports
            cfg = self._send_command(tn, f'show running-config interface {iface}', timeout=15)
            if not cfg or 'error' in cfg.lower():
                logger.warning(f"restore_factory: could not read running-config for {iface}")
                cfg = ''

            # Step 2: Remove service-ports from global context
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)

            svc_count = 0
            for line in cfg.split('\n'):
                ls = line.strip()
                if ls.startswith('service-port '):
                    parts = ls.split()
                    svc_num = parts[1] if len(parts) > 1 else ''
                    if svc_num:
                        tn.write(f'no service-port {svc_num}\n')
                        tn.read_until(b'#', timeout=5)
                        svc_count += 1

            # Step 3: Enter interface context, remove gemports then tconts
            tn.write(f'interface {iface}\n')
            tn.read_until(b'#', timeout=5)

            gem_count = 0
            for line in cfg.split('\n'):
                ls = line.strip()
                if ls.startswith('gemport '):
                    parts = ls.split()
                    gem_id = parts[1] if len(parts) > 1 else ''
                    if gem_id:
                        tn.write(f'no gemport {gem_id}\n')
                        tn.read_until(b'#', timeout=5)
                        gem_count += 1

            tcont_count = 0
            for line in cfg.split('\n'):
                ls = line.strip()
                if ls.startswith('tcont '):
                    parts = ls.split()
                    tcont_id = parts[1] if len(parts) > 1 else ''
                    if tcont_id:
                        tn.write(f'no tcont {tcont_id}\n')
                        tn.read_until(b'#', timeout=5)
                        tcont_count += 1

            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)

            logger.info(f"restore_factory: cleared {svc_count} service-port(s), {gem_count} gemport(s), {tcont_count} tcont(s) for {iface}")

            # Step 4: Enter pon-onu-mng context and send 'restore factory' (OMCI reset)
            tn.write(f'pon-onu-mng {iface}\n')
            tn.read_until(b'#', timeout=5)
            tn.write('restore factory\n')
            output = tn.read_until(b'#', timeout=20).decode('utf-8', errors='replace')
            logger.info(f"restore_factory: 'restore factory' output for {iface}: {output.strip()[:200]}")

            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()

            if 'error' in output.lower() and 'ambiguous' not in output.lower():
                return False, f'CLI error: {output.strip()[:100]}'
            return True, f'ONU {iface} factory reset — {svc_count} svc, {gem_count} gem, {tcont_count} tcont cleared + OMCI reset'
        except Exception as e:
            logger.error(f"restore_factory_onu failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def restore_factory_keep_config_onu(self, frame, slot, port, onu_id, is_epon=False):
        """Factory reset ONLY the ONU's internal OMCI config — the OLT-side
        config (interface tcont/gemport/service-port + pon-onu-mng section)
        is left untouched, so when the ONU comes back online and re-registers,
        the OLT re-pushes the stored pon-onu-mng config to it via OMCI.

        Use this for OMCI-capable ONUs (ZTE etc.) when the customer wants the
        modem wiped on its side but the service config must survive on the
        OLT. Only the targeted ONU is affected — nothing else changes.
        """
        prefix = 'epon-onu' if is_epon else 'gpon-onu'
        iface = f'{prefix}_{frame}/{slot}/{port}:{onu_id}'
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            self._send_command(tn, 'configure terminal', timeout=10)
            self._send_command(tn, f'pon-onu-mng {iface}', timeout=10)
            output, err = self._send_cmd_check(tn, 'restore factory', timeout=25)
            # Same firmware that asks "Confirm to reboot? [yes/no]:" may also
            # confirm factory restore — answer it so the command takes effect.
            if 'confirm' in output.lower() or '[yes/no]' in output.lower():
                output, err = self._send_cmd_check(tn, 'yes', timeout=25)
            self._send_command(tn, 'exit', timeout=5)
            self._send_command(tn, 'exit', timeout=5)
            tn.close()
            if err and 'ambiguous' not in err.lower():
                return False, f'CLI error: {err.strip()[:100]}'
            return True, (f'ONU {iface} factory reset — ONU-side config wiped, '
                          f'OLT config kept. OLT will re-provision via OMCI when the ONU re-registers.')
        except Exception as e:
            logger.error(f"restore_factory_keep_config_onu failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def restore_wifi_onu(self, frame, slot, port, onu_id, is_epon=False):
        """Reset WiFi settings on an ONU via OMCI — only WiFi reset, other config stays.
        Supports both GPON and EPON ONUs."""
        prefix = 'epon-onu' if is_epon else 'gpon-onu'
        iface = f'{prefix}_{frame}/{slot}/{port}:{onu_id}'
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'pon-onu-mng {iface}\n')
            tn.read_until(b'#', timeout=5)
            tn.write('restore wifi\n')
            output = tn.read_until(b'#', timeout=15).decode('utf-8', errors='replace')
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            if 'error' in output.lower() and 'ambiguous' not in output.lower():
                return False, f'CLI error: {output.strip()[:100]}'
            return True, f'ONU {frame}/{slot}/{port}:{onu_id} WiFi reset successfully'
        except Exception as e:
            logger.error(f"restore_wifi_onu failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def replace_onu(self, frame, slot, port, onu_id, new_serial, old_serial='',
                    is_epon=False, onu_type='All', progress_cb=None):
        """Replace ONU with new SN/MAC, preserving all config.

        Flow:
        1. Backup running-config from old ONU (service-ports, interface, pon-onu-mng)
        2. Delete old ONU from OLT
        3. Register new ONU with new SN (retry if needed)
        4. Wait for ONU interface to be ready
        5. Re-apply backed-up config (service-ports, interface, pon-onu-mng)
        6. Return success with details

        Supports both GPON and EPON.
        """
        import time

        def report(step, msg):
            logger.info(f"[replace_onu] {step}: {msg}")
            if progress_cb:
                try: progress_cb(step, msg)
                except: pass

        prefix = 'epon-onu' if is_epon else 'gpon-onu'
        olt_prefix = 'epon-olt' if is_epon else 'gpon-olt'
        iface = f'{prefix}_{frame}/{slot}/{port}:{onu_id}'
        pon_if = f'{olt_prefix}_{frame}/{slot}/{port}'

        report('backup', f'Backing up config for {iface} (old SN: {old_serial})')

        tn = self._connect()
        if not tn:
            return False, 'Telnet connection failed'

        try:
            # Step 1: Backup running-config
            cfg = self._send_command(tn, f'show running-config interface {iface}', timeout=15)
            cfg = self._join_wrapped_lines(cfg)
            if not cfg or 'error' in cfg.lower():
                report('backup', 'Failed to read running-config')
                tn.close()
                return False, 'Failed to read old ONU running-config'

            # The pon-onu-mng section is a SEPARATE running-config block —
            # 'show running-config interface' never includes it, and
            # 'show running-config pon-onu-mng <iface>' is rejected on V2.1.0.
            # Without it, replace/type-change silently loses PPPoE, WiFi,
            # VLAN mapping, TR-069, etc. Extract it from the full config
            # (same fallback as collect_onu_detail).
            if not is_epon:
                cfg_ponmng = self._send_command(tn, f'show running-config pon-onu-mng {iface}', timeout=15)
                if '%Error' in cfg_ponmng or 'Invalid' in cfg_ponmng:
                    global_cfg = self._send_command_idle(tn, 'show running-config')
                    cfg_ponmng = ''
                    in_mng = False
                    for line in global_cfg.split('\n'):
                        ls = line.strip()
                        if ls == f'pon-onu-mng {iface}':
                            in_mng = True
                            cfg_ponmng += line + '\n'
                            continue
                        if in_mng and (ls.startswith('pon-onu-mng ') or ls == '!' or ls == 'end'):
                            in_mng = False
                            continue
                        if in_mng:
                            cfg_ponmng += line + '\n'
                if cfg_ponmng.strip():
                    cfg = cfg + '\n' + self._join_wrapped_lines(cfg_ponmng)

            # Parse config into sections
            service_ports = []
            interface_lines = []
            pon_mng_lines = []
            current_section = None

            for line in cfg.split('\n'):
                ls = line.strip()
                if ls.startswith('service-port '):
                    service_ports.append(ls)
                    current_section = 'global'
                elif ls.startswith(f'interface {iface}'):
                    current_section = 'interface'
                elif ls.startswith(f'pon-onu-mng {iface}'):
                    current_section = 'pon-mng'
                elif ls == '!' or ls.startswith('!'):
                    current_section = None
                elif ls and current_section == 'interface':
                    interface_lines.append(ls)
                elif ls and current_section == 'pon-mng':
                    pon_mng_lines.append(ls)

            report('backup', f'Backed up: {len(service_ports)} service-ports, {len(interface_lines)} interface lines, {len(pon_mng_lines)} pon-onu-mng lines')

            # Step 2: Delete old ONU
            report('delete', f'Deleting old ONU {iface}')
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'interface {pon_if}\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'no onu {onu_id}\n')
            output = tn.read_until(b'#', timeout=15).decode('utf-8', errors='replace')
            if 'error' in output.lower() and 'ambiguous' not in output.lower():
                report('delete', f'Failed to delete: {output.strip()[:100]}')
                tn.write('exit\n'); tn.write('exit\n'); tn.close()
                return False, f'Failed to delete old ONU: {output.strip()[:100]}'
            report('delete', 'Old ONU deleted successfully')
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)

            # Step 3: Register new ONU
            time.sleep(1)
            report('register', f'Registering new ONU with SN: {new_serial}')

            # Retry registration up to 3 times (ONU slot may need time to clear)
            max_reg_retries = 3
            reg_success = False
            for attempt in range(max_reg_retries):
                tn.write(f'interface {pon_if}\n')
                tn.read_until(b'#', timeout=5)

                if is_epon:
                    if new_serial and not new_serial.startswith('EPON-'):
                        cmd = f'onu {onu_id} type {onu_type} mac {_format_epon_mac(new_serial)}'
                    else:
                        cmd = f'onu {onu_id} type {onu_type}'
                else:
                    cmd = f'onu {onu_id} type {onu_type} sn {new_serial}'

                tn.write(cmd + '\n')
                output = tn.read_until(b'#', timeout=10).decode('utf-8', errors='replace')
                tn.write('exit\n')
                tn.read_until(b'#', timeout=5)

                if 'error' not in output.lower() or 'ambiguous' in output.lower():
                    reg_success = True
                    report('register', f'New ONU registered successfully (attempt {attempt+1})')
                    break
                else:
                    report('register', f'Registration attempt {attempt+1} failed: {output.strip()[:80]}')
                    if attempt < max_reg_retries - 1:
                        time.sleep(2)

            if not reg_success:
                report('register', 'All registration attempts failed')
                tn.write('exit\n'); tn.close()
                return False, f'Registration failed after {max_reg_retries} attempts: {output.strip()[:100]}'

            # Step 4: Wait for ONU interface to be ready
            report('wait', 'Waiting for ONU to initialize...')
            time.sleep(3)

            max_ready_retries = 5
            ready = False
            for attempt in range(max_ready_retries):
                tn.write(f'interface {iface}\n')
                output = tn.read_until(b'#', timeout=5).decode('utf-8', errors='replace')
                if 'error' not in output.lower() and 'invalid' not in output.lower():
                    ready = True
                    report('wait', f'ONU interface ready (attempt {attempt+1})')
                    break
                report('wait', f'ONU not ready, retrying... (attempt {attempt+1}/{max_ready_retries})')
                time.sleep(2)

            if not ready:
                report('wait', 'ONU interface not ready after retries — config will be skipped')
                tn.write('exit\n'); tn.close()
                # ONU is registered but config couldn't be applied
                return True, f'ONU replaced (SN: {old_serial} -> {new_serial}) — registered but config could not be applied (ONU not ready). Please re-apply config manually.'

            # Step 5: Re-apply interface config
            report('apply', f'Applying {len(interface_lines)} interface config lines...')
            for line in interface_lines:
                tn.write(line + '\n')
                tn.read_until(b'#', timeout=5)

            # Re-apply service-ports — they belong to the interface gpon-onu
            # context too (global context rejects them with %Error 20200).
            # Must come AFTER tcont/gemport lines since vport maps to gemport.
            if service_ports:
                report('apply', f'Applying {len(service_ports)} service-ports...')
                for sp in service_ports:
                    tn.write(sp + '\n')
                    tn.read_until(b'#', timeout=5)

            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)

            # Re-apply pon-onu-mng config (GPON only — EPON uses ExtOAM)
            if pon_mng_lines and not is_epon:
                report('apply', f'Applying {len(pon_mng_lines)} pon-onu-mng config lines...')
                tn.write(f'pon-onu-mng {iface}\n')
                out = tn.read_until(b'#', timeout=5).decode('utf-8', errors='replace')
                if 'error' not in out.lower():
                    masked = 0
                    for line in pon_mng_lines:
                        # running-config masks secrets as '***' (e.g. tr069
                        # acs password) — replaying the literal would corrupt
                        # them. Skipping leaves the ONU's own stored value.
                        if '***' in line:
                            masked += 1
                            continue
                        tn.write(line + '\n')
                        tn.read_until(b'#', timeout=5)
                    if masked:
                        report('apply', f'Skipped {masked} masked-secret line(s) — ONU keeps stored values')
                    tn.write('exit\n')
                    tn.read_until(b'#', timeout=5)
                else:
                    report('apply', f'Could not enter pon-onu-mng context: {out.strip()[:80]}')

            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()

            report('done', f'ONU replaced: {old_serial} -> {new_serial}, config restored')
            return True, f'ONU replaced successfully (SN: {old_serial} -> {new_serial}), all config restored'

        except Exception as e:
            logger.error(f"replace_onu failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def change_onu_type(self, frame, slot, port, onu_id, serial, new_type, is_epon=False):
        """Change the registered ONU type on the OLT.

        Re-issuing 'onu N type X sn S' for an already-registered ONU is a
        silent no-op on ZTE C320 — the OLT replies '%Code 62391 ... This is
        a re-create operation.' but the type never changes (verified live on
        V2.1.0). The only way is 'no onu N' + re-register, which also wipes
        the gpon-onu interface + pon-onu-mng config — so this reuses the
        replace_onu backup/restore flow with the same serial.
        """
        ok, msg = self.replace_onu(
            frame, slot, port, onu_id,
            new_serial=serial, old_serial=serial,
            is_epon=is_epon, onu_type=new_type,
        )
        if ok:
            return True, f'ONU type changed to {new_type} (re-registered — brief downtime, config restored)'
        return ok, msg

    def register_onu(self, frame, slot, port, onu_id, onu_type='ZTE-F609', serial='', vlan=100, is_epon=False):
        """Pre-register a new ONU on the OLT"""
        try:
            onu_type = sanitize_cli_text(onu_type, 'onu_type', max_len=32, default='ZTE-F609')
            serial = sanitize_cli_text(serial, 'serial', max_len=32)
        except CliValidationError as e:
            return False, f'Invalid input: {e}'
        olt_prefix = 'epon-olt' if is_epon else 'gpon-olt'
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            def run(command, seconds):
                """Kirim perintah; kembalikan pesan bila OLT menolaknya."""
                out = self._send_command(tn, command, timeout=seconds).strip()
                refused = ('%error', '% invalid', '%code', 'incomplete command', 'return error')
                return f'CLI error: {out[:100]}' if any(m in out.lower() for m in refused) else None

            error = run('configure terminal', 5) or run(f'interface {olt_prefix}_{frame}/{slot}/{port}', 5)
            if not error:
                if is_epon and (not serial or serial.startswith('EPON-')):
                    cmd = f'onu {onu_id} type {onu_type}'
                elif is_epon:
                    cmd = f'onu {onu_id} type {onu_type} mac {_format_epon_mac(serial)}'
                else:
                    cmd = f'onu {onu_id} type {onu_type} sn {serial}'
                error = run(cmd, 10)
            self._send_command(tn, 'end', timeout=5)
            tn.write('exit\n'); tn.close()
            if error:
                return False, error
            return True, f'ONU {frame}/{slot}/{port}:{onu_id} registered with SN {serial}'
        except Exception as e:
            logger.error(f"register_onu failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def set_onu_name(self, frame, slot, port, onu_id, name='', description='', is_epon=False):
        """Hanya nama dan deskripsi; service tidak disentuh (dipakai migrasi ONU)."""
        try:
            name = sanitize_cli_text(name, 'name', max_len=64)
            description = sanitize_cli_text(description, 'description', max_len=128)
        except CliValidationError as e:
            return False, f'Invalid input: {e}'
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            prefix = 'epon-onu' if is_epon else 'gpon-onu'
            onu_if = f'{prefix}_{frame}/{slot}/{port}:{onu_id}'
            self._send_command(tn, 'configure terminal', timeout=5)
            out = self._send_command(tn, f'interface {onu_if}', timeout=5)
            if 'error' in out.lower() or 'invalid' in out.lower():
                tn.write('exit\n'); tn.close()
                return False, f'Failed to enter interface {onu_if}: {out}'
            if is_epon:
                if name or description:
                    self._send_command(tn, f'property description $${name}$${description}', timeout=5)
            else:
                if name:
                    self._send_command(tn, f'name {name}', timeout=5)
                if description:
                    self._send_command(tn, f'description {description}', timeout=5)
            self._send_command(tn, 'end', timeout=5)
            tn.write('exit\n'); tn.close()
            return True, f'Name set for {onu_if}'
        except Exception as e:
            logger.error(f"set_onu_name failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def configure_onu_profile(self, frame, slot, port, onu_id,
                               tcont_profile='default', traffic_profile='', sla_profile='',
                               tcont_id=1, gemport_id=1,
                               user_vlan=100, service_vlan=100, service_port=1, vport=1,
                               name='', description='', is_epon=False):
        """Configure TCONT/GEM/service-port for an ONU after registration.
        Also sets name, description, and EPON SLA.
        """
        try:
            tcont_profile = sanitize_cli_text(tcont_profile, 'tcont_profile', max_len=32, default='default')
            traffic_profile = sanitize_cli_text(traffic_profile, 'traffic_profile', max_len=32)
            sla_profile = sanitize_cli_text(sla_profile, 'sla_profile', max_len=32)
            name = sanitize_cli_text(name, 'name', max_len=64)
            description = sanitize_cli_text(description, 'description', max_len=128)
        except CliValidationError as e:
            return False, f'Invalid input: {e}'
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            onu_prefix = 'epon-onu' if is_epon else 'gpon-onu'
            onu_if = f'{onu_prefix}_{frame}/{slot}/{port}:{onu_id}'
            service_name = f'VLAN{user_vlan:04d}'

            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)

            # Enter ONU interface
            tn.write(f'interface {onu_if}\n')
            out = tn.read_until(b'#', timeout=5).decode(errors='replace')
            if 'error' in out.lower() or 'invalid' in out.lower():
                tn.write('exit\n'); tn.close()
                return False, f'Failed to enter interface {onu_if}: {out}'

            # Set name and description (EPON uses 'property description $$Name$$Desc')
            if is_epon:
                if name or description:
                    tn.write(f'property description $${name or ""}$${description or ""}\n')
                    tn.read_until(b'#', timeout=5)
                # EPON: attach SLA profile for speed limiting
                if sla_profile:
                    tn.write(f'sla-profile {sla_profile} vport {vport}\n')
                    tn.read_until(b'#', timeout=5)
            else:
                if name:
                    tn.write(f'name {name}\n')
                    tn.read_until(b'#', timeout=5)
                if description:
                    tn.write(f'description {description}\n')
                    tn.read_until(b'#', timeout=5)

            # TCONT/GEM are GPON-only — EPON uses service-port directly
            if not is_epon:
                tn.write(f'tcont {tcont_id} name {service_name} profile {tcont_profile}\n')
                out = tn.read_until(b'#', timeout=5).decode(errors='replace')
                if '%' in out and 'error' in out.lower():
                    # Fallback without name
                    tn.write(f'tcont {tcont_id} profile {tcont_profile}\n')
                    out2 = tn.read_until(b'#', timeout=5).decode(errors='replace')
                    if '%' in out2 and 'error' in out2.lower():
                        # Fallback to 'default' profile
                        tn.write(f'tcont {tcont_id} name {service_name} profile default\n')
                        out3 = tn.read_until(b'#', timeout=5).decode(errors='replace')
                        if '%' in out3 and 'error' in out3.lower():
                            tn.write(f'tcont {tcont_id} profile default\n')
                            tn.read_until(b'#', timeout=5)

                # GEM port
                tn.write(f'gemport {gemport_id} tcont {tcont_id}\n')
                tn.read_until(b'#', timeout=5)

                # Traffic profile (download speed limit)
                if traffic_profile:
                    tn.write(f'gemport {gemport_id} traffic-limit downstream {traffic_profile}\n')
                    tn.read_until(b'#', timeout=5)

            # Service port (applies to both GPON and EPON)
            tn.write(f'service-port {service_port} vport {vport} user-vlan {user_vlan} vlan {service_vlan}\n')
            tn.read_until(b'#', timeout=5)

            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.close()
            return True, f'Profile configured for {onu_if}'
        except Exception as e:
            logger.error(f"configure_onu_profile failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def register_and_configure(self, frame, slot, port, onu_id, onu_type='All',
                                serial='', vlan=100, tcont_profile='default',
                                name='', description='', is_epon=False, sla_profile=''):
        """Register ONU + configure profile matching oltc320 register_onu_stepbystep().
        Uses 'type All' (universal), step-by-step with error checking, 2s sleep.
        """
        try:
            onu_type = sanitize_cli_text(onu_type, 'onu_type', max_len=32, default='All')
            serial = sanitize_cli_text(serial, 'serial', max_len=32)
            tcont_profile = sanitize_cli_text(tcont_profile, 'tcont_profile', max_len=32, default='default')
            name = sanitize_cli_text(name, 'name', max_len=64)
            description = sanitize_cli_text(description, 'description', max_len=128)
            sla_profile = sanitize_cli_text(sla_profile, 'sla_profile', max_len=32)
        except CliValidationError as e:
            return False, f'Invalid input: {e}'
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            service_name = f'VLAN{vlan:04d}'
            onu_prefix = 'epon-onu' if is_epon else 'gpon-onu'
            olt_prefix = 'epon-olt' if is_epon else 'gpon-olt'
            onu_if = f'{onu_prefix}_{frame}/{slot}/{port}:{onu_id}'
            pon_if = f'{olt_prefix}_{frame}/{slot}/{port}'

            # Step 1: end (clean state)
            self._send_command(tn, 'end')

            # Step 2: configure terminal
            self._send_command(tn, 'configure terminal')

            # Step 3: enter PON interface
            _, err = self._send_cmd_check(tn, f'interface {pon_if}')
            if err:
                tn.write('end\n'); tn.close()
                return False, f'Failed to enter PON interface: {err}'

            # Step 4: register ONU (type All per oltc320 reference)
            if is_epon and (not serial or serial.startswith('EPON-')):
                _, err = self._send_cmd_check(tn, f'onu {onu_id} type {onu_type}')
            elif is_epon:
                _, err = self._send_cmd_check(tn, f'onu {onu_id} type {onu_type} mac {_format_epon_mac(serial)}')
            else:
                _, err = self._send_cmd_check(tn, f'onu {onu_id} type {onu_type} sn {serial}')
            if err:
                tn.write('end\n'); tn.close()
                return False, f'Registration failed: {err}'

            # Step 5: exit PON interface
            self._send_command(tn, 'exit')

            # Step 6: sleep 2s (oltc320 reference — ONU needs time to initialize)
            import time
            time.sleep(2)

            # Step 7: enter ONU interface
            _, err = self._send_cmd_check(tn, f'interface {onu_if}')
            if err:
                # ONU interface not ready — registration succeeded but config skipped
                logger.warning(f"ONU interface not ready after registration: {err}")
                self._send_command(tn, 'end')
                tn.close()
                return True, f'ONU {frame}/{slot}/{port}:{onu_id} registered (config skipped - ONU not ready)'

            if is_epon:
                # EPON ONU interface has no 'name'/'description'/'tcont'/'gemport' keywords
                # (GPON OMCI concepts) — only 'service-port' applies directly.
                # Name/description uses 'property description $$Name$$Description' format.
                if name or description:
                    self._send_cmd_check(tn, f'property description $${name or ""}$${description or ""}')
                if sla_profile:
                    self._send_cmd_check(tn, f'sla-profile {sla_profile} vport 1')
                self._send_cmd_check(tn, f'service-port 1 vport 1 user-vlan {vlan} vlan {vlan}')
                self._send_command(tn, 'end')
                tn.close()
                return True, f'ONU {frame}/{slot}/{port}:{onu_id} registered with basic bridge service (VLAN {vlan})'

            # Step 8: set name/description if provided
            if name:
                self._send_command(tn, f'name {name}')
            if description:
                self._send_command(tn, f'description {description}')

            # Step 9: TCONT — try specified profile, then default
            tcont_ok = False
            _, err = self._send_cmd_check(tn, f'tcont 1 name {service_name} profile {tcont_profile}')
            if err:
                # Try without name
                _, err2 = self._send_cmd_check(tn, f'tcont 1 profile {tcont_profile}')
                if err2:
                    # Fallback to 'default' profile
                    logger.warning(f"[register_and_configure] TCONT profile '{tcont_profile}' not found, using 'default'")
                    _, err3 = self._send_cmd_check(tn, f'tcont 1 name {service_name} profile default')
                    if err3:
                        _, err4 = self._send_cmd_check(tn, 'tcont 1 profile default')
                        if err4:
                            logger.error(f"[register_and_configure] TCONT config failed: {err4}")
                        else:
                            tcont_ok = True
                    else:
                        tcont_ok = True
                else:
                    tcont_ok = True
            else:
                tcont_ok = True

            # Step 10: GEM port
            _, gem_err = self._send_cmd_check(tn, 'gemport 1 tcont 1')
            if gem_err:
                logger.warning(f"[register_and_configure] GEM port config failed: {gem_err}")

            # Step 11: service-port
            _, sp_err = self._send_cmd_check(tn, f'service-port 1 vport 1 user-vlan {vlan} vlan {vlan}')
            if sp_err:
                logger.warning(f"[register_and_configure] service-port config failed: {sp_err}")

            # Step 12: exit and end
            self._send_command(tn, 'end')
            tn.close()

            # G7: Read-back verification
            verify_state = self._verify_onu_registered(frame, slot, port, onu_id, is_epon)
            if verify_state:
                logger.info(f"[register_and_configure] Read-back OK: ONU {frame}/{slot}/{port}:{onu_id} state={verify_state}")
                return True, f'ONU {frame}/{slot}/{port}:{onu_id} registered and configured (state={verify_state})'
            else:
                logger.warning(f"[register_and_configure] Read-back: ONU {frame}/{slot}/{port}:{onu_id} not found")
                return True, f'ONU {frame}/{slot}/{port}:{onu_id} registered and configured — verification pending'
        except Exception as e:
            logger.error(f"register_and_configure failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def register_vendor_template(self, frame, slot, port, onu_id, serial,
                                  template='bridge', onu_type='All',
                                  tcont_profile='1G', vlan=100,
                                  name='', description='',
                                  extra=None, is_epon=False):
        """Register ONU with vendor-specific service template.
        Uses step-by-step commands matching oltc320 reference.
        Templates: bridge, pppoe, fiberhome_veip, zte_full, zte_single, huawei_full, zte_multi
        """
        # Defense-in-depth: routes_onu.py already sanitizes this payload at
        # the HTTP boundary, but re-validate here too in case this method is
        # ever called from another path — every value below eventually lands
        # in an f-string CLI command sent over Telnet, and each command is
        # one line, so an unsanitized newline lets a caller smuggle in a
        # second, arbitrary command.
        try:
            name = sanitize_cli_text(name, 'name', max_len=64)
            description = sanitize_cli_text(description, 'description', max_len=128)
            serial = sanitize_cli_text(serial, 'serial', max_len=32)
            onu_type = sanitize_cli_text(onu_type, 'onu_type', max_len=32, default='All')
            tcont_profile = sanitize_cli_text(tcont_profile, 'tcont_profile', max_len=32)
            extra = sanitize_cli_dict(extra) if extra else {}
        except CliValidationError as e:
            return False, f'Invalid input: {e}'
        # Auto-detect VEIP from serial: ZTE (ZTEG) = iphost, non-ZTE = VEIP
        sn_upper = (serial or '').upper()
        if sn_upper.startswith('ZTEG'):
            extra['use_veip'] = ''  # ZTE ONU → iphost mode
        else:
            extra['use_veip'] = 'true'  # non-ZTE ONU → VEIP mode
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            import time
            onu_prefix = 'epon-onu' if is_epon else 'gpon-onu'
            olt_prefix = 'epon-olt' if is_epon else 'gpon-olt'
            onu_if = f'{onu_prefix}_{frame}/{slot}/{port}:{onu_id}'
            pon_if = f'{olt_prefix}_{frame}/{slot}/{port}'
            registered_here = False   # True setelah 'onu N type ... sn ...' sukses di sesi ini
            service_name = f'VLAN{vlan:04d}'

            # Step 1: end + configure terminal
            self._send_command(tn, 'end')
            self._send_command(tn, 'configure terminal')

            # Step 2: Register ONU on PON interface
            _, err = self._send_cmd_check(tn, f'interface {pon_if}')
            if err:
                self._send_command(tn, 'end'); tn.close()
                return False, f'Failed to enter PON interface: {err}'

            if is_epon and (not serial or serial.startswith('EPON-')):
                _, err = self._send_cmd_check(tn, f'onu {onu_id} type {onu_type}')
            elif is_epon:
                _, err = self._send_cmd_check(tn, f'onu {onu_id} type {onu_type} mac {_format_epon_mac(serial)}')
            else:
                _, err = self._send_cmd_check(tn, f'onu {onu_id} type {onu_type} sn {serial}')
            if err:
                self._send_command(tn, 'end'); tn.close()
                return False, f'Registration failed: {err}'
            registered_here = True

            self._send_command(tn, 'exit')

            if is_epon:
                # EPON ONUs are managed via ZTE ExtOAM ('pon-onu-mng'), not GPON OMCI.
                # Vendor OMCI templates below (tcont/gemport/wan-ip/tr069-mgmt/security-mgmt,
                # WiFi SSID via OMCI UNI ports) do not apply to EPON and would only produce
                # CLI errors. Set name/description via 'property description' and provide
                # a basic working bridge service instead.
                time.sleep(2)
                _, err = self._send_cmd_check(tn, f'interface {onu_if}')
                if err:
                    logger.warning(f"EPON ONU interface not ready after registration: {err}")
                    self._send_command(tn, 'end'); tn.close()
                    return True, f'ONU {frame}/{slot}/{port}:{onu_id} registered (basic service skipped - ONU not ready)'
                if name or description:
                    self._send_cmd_check(tn, f'property description $${name or ""}$${description or ""}')
                self._send_cmd_check(tn, f'service-port 1 vport 1 user-vlan {vlan} vlan {vlan}')
                self._send_command(tn, 'exit')
                self._send_command(tn, 'end')
                tn.close()
                return True, (f'ONU {frame}/{slot}/{port}:{onu_id} registered with basic bridge service '
                              f'(VLAN {vlan}). EPON uses ExtOAM management, not OMCI — template "{template}" '
                              f'features (WiFi SSID/PPPoE/TR069/VEIP) are GPON-only and were not applied.')

            # Step 2b: Ensure ONU type has wifi UNI ports defined (for OMCI SSID config)
            # This prevents 'UNI does not exist' error when configuring SSID
            # Parse dynamic SSID list from extra.ssids (JSON array) or fall back to old fields
            import json as _json_ssid
            ssids_raw = extra.get('ssids', '[]')
            if isinstance(ssids_raw, str):
                ssids_list = _json_ssid.loads(ssids_raw) if ssids_raw else []
            else:
                ssids_list = ssids_raw or []
            # Backward compat: build ssids_list from old ssid1/ssid2 fields if no dynamic list
            if not ssids_list:
                if template == 'zte_single' and extra.get('ssid_name'):
                    ssids_list = [{'port': 'wifi_0/1', 'name': extra.get('ssid_name', ''),
                                   'pass': extra.get('ssid_pass', ''), 'auth': extra.get('ssid_auth', 'wpa2'),
                                   'vlan': '', 'enabled': True, 'hidden': False}]
                elif template in ('zte_full', 'zte_multi'):
                    if extra.get('ssid1_name'):
                        ssids_list.append({'port': 'wifi_0/1', 'name': extra.get('ssid1_name', ''),
                                          'pass': extra.get('ssid1_pass', ''), 'auth': extra.get('ssid1_auth', 'wpa2'),
                                          'vlan': '', 'enabled': True, 'hidden': False})
                    if extra.get('ssid2_name'):
                        ssids_list.append({'port': 'wifi_0/5', 'name': extra.get('ssid2_name', ''),
                                          'pass': extra.get('ssid2_pass', ''), 'auth': extra.get('ssid2_auth', 'wpa2'),
                                          'vlan': '', 'enabled': True, 'hidden': False})
            needs_wifi = any(s.get('name') for s in ssids_list)
            if needs_wifi:
                self._send_command(tn, 'pon')
                # Collect unique wifi ports from ssids_list + defaults
                wifi_ports_set = set()
                for s in ssids_list:
                    wifi_port = s.get('port', 'wifi_0/1')
                    if s.get('name'):
                        wifi_ports_set.add(wifi_port)
                # Always include default ports for compatibility
                wifi_ports_set.update(['wifi_0/1', 'wifi_0/2'])
                if template in ('zte_full', 'zte_multi'):
                    wifi_ports_set.update(['wifi_0/5', 'wifi_0/6'])
                # Sort by port number
                wifi_ports = sorted(wifi_ports_set, key=lambda p: int(p.split('/')[-1]))
                for wp in wifi_ports:
                    _, werr = self._send_cmd_check(tn, f'onu-type-if {onu_type} {wp}', timeout=10)
                    if werr:
                        logger.info(f"[register] onu-type-if {onu_type} {wp}: {werr} (may already exist)")
                    else:
                        logger.info(f"[register] onu-type-if {onu_type} {wp}: OK")
                self._send_command(tn, 'exit')

            # Step 3: sleep 2s (ONU initialization)
            time.sleep(2)

            # Step 4: enter ONU interface
            _, err = self._send_cmd_check(tn, f'interface {onu_if}')
            if err:
                logger.warning(f"ONU interface not ready: {err}")
                self._send_command(tn, 'end'); tn.close()
                return True, f'ONU {frame}/{slot}/{port}:{onu_id} registered (config skipped)'

            # Helper: send command with error tracking
            last_err = None
            def sc(cmd):
                nonlocal last_err
                out, err = self._send_cmd_check(tn, cmd, timeout=10)
                safe_cmd = _mask_cli_secrets(cmd)
                if err:
                    logger.warning(f"[register_vendor_template] CMD FAILED: '{safe_cmd}' -> {err}")
                    last_err = err
                else:
                    logger.info(f"[register_vendor_template] CMD OK: '{safe_cmd}'")

            # Helper: TCONT with profile fallback
            def sc_tcont(tcont_id, svc_name, profile):
                if profile and profile != 'default':
                    _, e1 = self._send_cmd_check(tn, f'tcont {tcont_id} name {svc_name} profile {profile}', timeout=10)
                    if not e1:
                        logger.info(f"[register_vendor_template] CMD OK: tcont {tcont_id} profile {profile}")
                        return
                    _, e2 = self._send_cmd_check(tn, f'tcont {tcont_id} profile {profile}', timeout=10)
                    if not e2:
                        logger.info(f"[register_vendor_template] CMD OK: tcont {tcont_id} profile {profile} (no name)")
                        return
                    logger.warning(f"[register_vendor_template] TCONT profile '{profile}' not found, falling back to 'default'")
                _, e3 = self._send_cmd_check(tn, f'tcont {tcont_id} name {svc_name} profile default', timeout=10)
                if e3:
                    _, e4 = self._send_cmd_check(tn, f'tcont {tcont_id} profile default', timeout=10)
                    if e4:
                        logger.warning(f"[register_vendor_template] CMD FAILED: tcont {tcont_id} profile default -> {e4}")
                        last_err = e4
                    else:
                        logger.info(f"[register_vendor_template] CMD OK: tcont {tcont_id} profile default (no name)")
                else:
                    logger.info(f"[register_vendor_template] CMD OK: tcont {tcont_id} profile default")

            # Helper: send command but don't fail on error (e.g. wifi ssid not supported on all ONU models)
            def sc_warn(cmd):
                out, err = self._send_cmd_check(tn, cmd, timeout=10)
                safe_cmd = _mask_cli_secrets(cmd)
                if err:
                    logger.warning(f"[register_vendor_template] CMD WARN (non-fatal): '{safe_cmd}' -> {err}")
                else:
                    logger.info(f"[register_vendor_template] CMD OK: '{safe_cmd}'")

            # Set name/description on ONU interface
            if name:
                sc(f'name {name}')
            if description:
                sc(f'description {description}')

            provision_fn = {
                'bridge': self._provision_bridge,
                'pppoe': self._provision_pppoe,
                'fiberhome_veip': self._provision_fiberhome_veip,
                'zte_full': self._provision_zte_full,
                'zte_single': self._provision_zte_single,
                'huawei_full': self._provision_huawei_full,
                'zte_multi': self._provision_zte_multi,
                'nokia': self._provision_nokia,
            }.get(template)
            if provision_fn:
                provision_fn(tn, sc, sc_warn, sc_tcont, onu_if, pon_if, vlan, tcont_profile, service_name, extra, ssids_list)

            # Step 5: SSID config — separate session after delay for ONU config state "success"
            # OMCI SSID commands require ONU to have processed initial config first
            ssid_needed = any(s.get('name') for s in ssids_list)
            if ssid_needed:
                self._send_command(tn, 'end')
                logger.info("[register] Waiting 5s for ONU config state to reach 'success' before SSID config...")
                time.sleep(5)
                self._send_command(tn, 'configure terminal')
                self._send_command(tn, f'pon-onu-mng {onu_if}')

                # Dynamic SSID config — iterate over all SSIDs in ssids_list
                logger.info(f"[register_vendor_template] WiFi SSID config: {len(ssids_list)} SSIDs to configure")
                for s in ssids_list:
                    ssid_name = (s.get('name') or '').replace(' ', '_')
                    if not ssid_name:
                        continue
                    wp = s.get('port', 'wifi_0/1')
                    ssid_pass = s.get('pass', '')
                    ssid_auth = s.get('auth', 'wpa2')
                    ssid_enabled = s.get('enabled', True)
                    ssid_hidden = s.get('hidden', False)
                    logger.info(f"[register_vendor_template] WiFi SSID {wp}: name='{ssid_name}' auth='{ssid_auth}' pass={'***' if ssid_pass else '(empty)'} enabled={ssid_enabled} hidden={ssid_hidden}")
                    # Enable/disable WiFi radio interface
                    if ssid_enabled:
                        sc_warn(f'interface wifi {wp} state unlock')
                    else:
                        sc_warn(f'interface wifi {wp} state lock')
                        continue  # No need to config SSID if disabled
                    # Set SSID name + hide/show
                    hide_str = 'enable' if ssid_hidden else 'disable'
                    sc_warn(f'ssid ctrl {wp} name {ssid_name} hide {hide_str}')
                    if ssid_auth != 'open':
                        auth_mode = {'wpa2': 'wpa2-psk', 'wpa': 'wpa-psk', 'mixed': 'wpa-wpa2-psk'}.get(ssid_auth, 'wpa2-psk')
                        # Send auth commands — retry once if first attempt fails (ONU may still be initializing)
                        for attempt in range(2):
                            _, auth_err = self._send_cmd_check(tn, f'ssid auth wpa {wp} {auth_mode}', timeout=10)
                            if auth_err:
                                logger.warning(f"[register_vendor_template] WiFi auth mode attempt {attempt+1} FAILED: 'ssid auth wpa {wp} {auth_mode}' -> {auth_err}")
                                if attempt == 0:
                                    time.sleep(3)
                                    continue
                            else:
                                logger.info(f"[register_vendor_template] WiFi auth mode OK: 'ssid auth wpa {wp} {auth_mode}'")
                            break
                        sc_warn(f'ssid auth wpa {wp} encrypt aes')
                        if ssid_pass:
                            sc_warn(f'ssid auth wpa {wp} key {ssid_pass}')
                    else:
                        # Open auth: clear WPA config then set WEP open-system (ZTE's way of truly open auth)
                        sc_warn(f'no ssid auth wpa {wp}')
                        sc_warn(f'ssid auth wep {wp} open-system')
                        logger.info(f'[register_onu_template] Open auth set for {wp}: no ssid auth wpa, wep open-system')

            # Exit all contexts
            self._send_command(tn, 'end')
            tn.close()
            if last_err:
                # 'onu N ... sn ...' sudah masuk OLT tapi konfigurasi gagal, dan ONU
                # tidak disimpan ke DB → ghost: slot terpakai di OLT, register ulang
                # ditolak. Batalkan registrasi agar OLT kembali bersih.
                if registered_here:
                    return False, f'CLI error: {last_err} — {self._rollback_registration(pon_if, onu_id)}'
                return False, f'CLI error: {last_err}'

            # G7: Read-back verification
            verify_state = self._verify_onu_registered(frame, slot, port, onu_id, is_epon)
            if verify_state:
                logger.info(f"[register_vendor_template] Read-back OK: ONU {frame}/{slot}/{port}:{onu_id} state={verify_state}")
                return True, f'ONU {frame}/{slot}/{port}:{onu_id} registered ({template}, state={verify_state})'
            else:
                logger.warning(f"[register_vendor_template] Read-back: ONU {frame}/{slot}/{port}:{onu_id} not found in state table")
                return True, f'ONU {frame}/{slot}/{port}:{onu_id} registered ({template}) — verification pending'
        except Exception as e:
            logger.error(f"register_vendor_template failed: {e}")
            try: tn.close()
            except: pass
            if locals().get('registered_here'):
                return False, f'{e} — {self._rollback_registration(pon_if, onu_id)}'
            return False, str(e)

    def _verify_onu_registered(self, frame, slot, port, onu_id, is_epon=False):
        """Read-back verification: check if ONU is registered by reading ONU state table.
        Returns state string (e.g. 'ready', 'offline') if found, None if not found."""
        olt_prefix = 'epon-olt' if is_epon else 'gpon-olt'
        pon_if = f'{olt_prefix}_{frame}/{slot}/{port}'
        try:
            import time as _t
            _t.sleep(2)  # Give OLT time to update state table
            tn = self._connect()
            if not tn:
                return None
            self._send_command(tn, 'enable', timeout=5)
            cmd = f'show epon onu state {pon_if}' if is_epon else f'show gpon onu state {pon_if}'
            out = self._send_command(tn, cmd, timeout=15)
            tn.close()
            if not out:
                return None
            # Parse output for ONU ID — lines like: "1  ready   ZTEG...  onu_..."
            for line in out.split('\n'):
                parts = line.split()
                if len(parts) >= 2 and parts[0] == str(onu_id):
                    return parts[1] if len(parts) > 1 else 'found'
            return None
        except Exception as e:
            logger.debug(f"_verify_onu_registered: {e}")
            return None

    def _provision_bridge(self, tn, sc, sc_warn, sc_tcont, onu_if, pon_if, vlan, tcont_profile, service_name, extra, ssids_list):
        """Extracted verbatim from register_vendor_template's 'bridge' branch (Finding 5 refactor — behavior-preserving)."""
        sc_tcont(1, service_name, tcont_profile)
        sc('gemport 1 tcont 1')
        sc(f'service-port 1 vport 1 user-vlan {vlan} vlan {vlan}')

    def _provision_pppoe(self, tn, sc, sc_warn, sc_tcont, onu_if, pon_if, vlan, tcont_profile, service_name, extra, ssids_list):
        """Extracted verbatim from register_vendor_template's 'pppoe' branch (Finding 5 refactor — behavior-preserving)."""
        sc_tcont(1, service_name, tcont_profile)
        sc('gemport 1 tcont 1')
        sc(f'service-port 1 vport 1 user-vlan {vlan} vlan {vlan}')
        self._send_command(tn, 'exit')  # exit ONU interface
        self._send_command(tn, f'pon-onu-mng {onu_if}')
        sc(f'service INTERNET gemport 1 vlan {vlan}')
        sc_warn(f'vlan port eth_0/1 mode hybrid def-vlan {vlan}')
        sc_warn(f'vlan port eth_0/2 mode hybrid def-vlan {vlan}')
        sc_warn(f'vlan port eth_0/3 mode hybrid def-vlan {vlan}')
        sc_warn(f'vlan port eth_0/4 mode hybrid def-vlan {vlan}')
        pppoe_user = extra.get('pppoe_user', '')
        pppoe_pass = extra.get('pppoe_pass', '')
        vlan_profile = extra.get('vlan_profile', 'pppoe')
        if pppoe_user:
            sc(f'wan-ip 1 mode pppoe username {pppoe_user} password {pppoe_pass} vlan-profile {vlan_profile} host 1')
        else:
            sc(f'wan-ip 1 mode pppoe vlan-profile {vlan_profile} host 1')

    def _provision_fiberhome_veip(self, tn, sc, sc_warn, sc_tcont, onu_if, pon_if, vlan, tcont_profile, service_name, extra, ssids_list):
        """Extracted verbatim from register_vendor_template's 'fiberhome_veip' branch (Finding 5 refactor — behavior-preserving)."""
        # Read from vlans array if present (N-VLAN dynamic), fall back to the
        # 3 legacy individual fields. Blank/non-numeric rows are skipped.
        vlans_arr = extra.get('vlans', [])
        if isinstance(vlans_arr, str):
            import json as _j
            try: vlans_arr = _j.loads(vlans_arr)
            except: vlans_arr = []
        vlans = []
        for v in (vlans_arr if isinstance(vlans_arr, list) else []):
            if not isinstance(v, dict):
                continue
            vid = str(v.get('vlan', '') or '').strip()
            try:
                vid = str(int(vid))
            except (ValueError, TypeError):
                continue
            vlans.append({'vlan': vid, 'label': str(v.get('label', '') or '')})
        vlans = _dedupe_vlan_rows(vlans)
        if not vlans:
            vlans = [
                {'vlan': str(extra.get('tr069_vlan') or 1010), 'label': 'TR069'},
                {'vlan': str(extra.get('internet_vlan') or 30), 'label': 'Internet'},
                {'vlan': str(extra.get('voip_vlan') or 151), 'label': 'VoIP'},
            ]
        n = len(vlans)
        # Internet = first entry labelled 'internet' (else #2, else #1);
        # TR069 = first labelled 'tr069' (else #1).
        def _find_vlan(keyword, fallback_idx):
            for v in vlans:
                if keyword in v['label'].lower():
                    return v['vlan']
            return vlans[min(fallback_idx, n - 1)]['vlan']
        internet_vlan = _find_vlan('internet', 1)
        tr069_vlan = _find_vlan('tr069', 0)
        acs_url = extra.get('acs_url', '') or 'http://192.168.54.254:7547'
        acs_user = extra.get('acs_user', '') or 'acs'
        acs_pass = extra.get('acs_pass', '') or 'acs'
        traffic_profile = extra.get('traffic_profile', '')
        # WAN config for internet service
        wan_mode = extra.get('wan_mode', 'bridge')  # bridge|pppoe|dhcp|static
        pppoe_user = extra.get('pppoe_user', '')
        pppoe_pass = extra.get('pppoe_pass', '')
        vlan_profile = extra.get('vlan_profile', '')
        wan_ip_mode = extra.get('wan_ip_mode', '')  # PPPoE|DHCP|STATIC
        # sn-bind enable sn
        sc('sn-bind enable sn')
        # TCONTs + gemports + service-ports — one set per VLAN (no name —
        # matching running-config)
        for i in range(1, n + 1):
            sc_tcont(i, '', tcont_profile)
            sc(f'gemport {i} tcont {i}')
            if i == 1 and traffic_profile:
                sc(f'gemport 1 traffic-limit downstream {traffic_profile}')
        for i, v in enumerate(vlans, 1):
            sc(f'service-port {i} vport {i} user-vlan {v["vlan"]} vlan {v["vlan"]}')
        self._send_command(tn, 'exit')
        self._send_command(tn, f'pon-onu-mng {onu_if}')
        # Safe-replace: delete old service entries to prevent error 63869.
        # Delete BOTH the legacy 'serviceN' names and the bare-index names so
        # ONUs provisioned either way are cleaned.
        for i in range(1, max(3, n) + 1):
            self._send_command(tn, f'no service service{i}', timeout=10)
            if i >= 2:
                self._send_command(tn, f'no service {i}', timeout=10)
        for nw in range(1, max(3, n) + 1):
            self._send_command(tn, f'no wan {nw}', timeout=10)
            self._send_command(tn, f'no wan-ip {nw}', timeout=10)
            self._send_command(tn, f'no pppoe {nw}', timeout=10)
        import time as _t; _t.sleep(1)
        # Service names matching running-config: service1, 2, 3, ...
        for i, v in enumerate(vlans, 1):
            name = 'service1' if i == 1 else str(i)
            sc(f'service {name} gemport {i} vlan {v["vlan"]}')
        sc('vlan port veip_1 mode hybrid')
        sc_warn(f'vlan port eth_0/1 mode tag vlan {internet_vlan}')
        sc_warn(f'vlan port eth_0/2 mode tag vlan {internet_vlan}')
        sc_warn(f'vlan port eth_0/3 mode tag vlan {internet_vlan}')
        sc_warn(f'vlan port eth_0/4 mode tag vlan {internet_vlan}')
        sc_warn(f'vlan port wifi_0/1 mode tag vlan {internet_vlan}')
        # WAN config for internet service (VEIP mode — always host 1)
        if wan_mode == 'pppoe' and pppoe_user:
            if vlan_profile:
                sc(f'wan-ip 2 mode pppoe username {pppoe_user} password {pppoe_pass} vlan-profile {vlan_profile} host 1')
                sc('wan-ip 2 ping-response enable traceroute-response enable')
            else:
                # No vlan-profile — use pppoe nat mode instead
                sc(f'pppoe 2 nat enable user {pppoe_user} password {pppoe_pass}')
                sc('wan 2 service internet host 1')
        elif wan_mode == 'dhcp' or wan_ip_mode == 'DHCP':
            if vlan_profile:
                sc(f'wan-ip 2 mode dhcp vlan-profile {vlan_profile} host 1')
                sc('wan-ip 2 ping-response enable traceroute-response enable')
        elif wan_ip_mode == 'STATIC':
            ip_addr = extra.get('ip_address', '')
            subnet = extra.get('subnet_mask', '')
            ip_prof = extra.get('ip_profile', '')
            if ip_prof and vlan_profile:
                sc(f'wan-ip 2 mode static ip-profile {ip_prof} vlan-profile {vlan_profile} host 1')
            elif ip_addr and vlan_profile:
                sc(f'wan-ip 2 mode static ip-address {ip_addr} mask {subnet} vlan-profile {vlan_profile} host 1')
            sc('wan-ip 2 ping-response enable traceroute-response enable')
        # TR069 uses tr069-mgmt VLAN tagging — no separate wan-ip needed
        # (wan-ip 1 on same host 1 would conflict with wan-ip 2)
        sc('tr069-mgmt 1 state unlock')
        sc(f'tr069-mgmt 1 acs {acs_url} validate basic username {acs_user} password {acs_pass}')
        sc(f'tr069-mgmt 1 tag pri 0 vlan {tr069_vlan}')

    def _provision_nokia(self, tn, sc, sc_warn, sc_tcont, onu_if, pon_if, vlan, tcont_profile, service_name, extra, ssids_list):
        """Nokia ONT (e.g. G-010/G-240 series) provisioning on ZTE C320.

        Differences vs fiberhome_veip:
          - services have arbitrary names (row label, else the VLAN id) and all
            normally share 'gemport 1' with 'cos 0' — per-row gemport/cos
            fields can override
          - 'security-mgmt <port> ... protocol web' (Nokia web port is 212)
          - no implicit 'vlan port eth_*' lines — per-port LAN/WiFi mapping
            comes from extra.port_map (empty = skip entirely)

        Reference running-config (pon-onu-mng section):
            service ACS gemport 1 cos 0 vlan 100
            service 300 gemport 1 cos 0 vlan 300
            vlan port veip_1 mode hybrid
            tr069-mgmt 1 state unlock
            tr069-mgmt 1 acs http://...:7547 validate basic username X password Y
            tr069-mgmt 1 tag pri 0 vlan 100
            security-mgmt 212 state enable mode forward protocol web
        """
        # Dynamic VLAN list — same normalization as _provision_fiberhome_veip:
        # rows {vlan, label, cos?, gemport?}, blank/non-numeric vlan skipped,
        # empty list falls back to the 3 legacy individual fields.
        vlans_arr = extra.get('vlans', [])
        if isinstance(vlans_arr, str):
            import json as _j
            try: vlans_arr = _j.loads(vlans_arr)
            except Exception: vlans_arr = []
        vlans = []
        for v in (vlans_arr if isinstance(vlans_arr, list) else []):
            if not isinstance(v, dict):
                continue
            vid = str(v.get('vlan', '') or '').strip()
            try:
                vid = str(int(vid))
            except (ValueError, TypeError):
                continue
            vlans.append({
                'vlan': vid,
                'label': str(v.get('label', '') or '').strip().replace(' ', '_'),
                'cos': str(v.get('cos', '') or '0'),
                'gemport': str(v.get('gemport', '') or '1'),
            })
        vlans = _dedupe_vlan_rows(vlans)
        if not vlans:
            vlans = [
                {'vlan': str(extra.get('tr069_vlan') or 1010), 'label': 'ACS', 'cos': '0', 'gemport': '1'},
                {'vlan': str(extra.get('internet_vlan') or 30), 'label': 'Internet', 'cos': '0', 'gemport': '1'},
                {'vlan': str(extra.get('voip_vlan') or 151), 'label': 'VoIP', 'cos': '0', 'gemport': '1'},
            ]
        n = len(vlans)

        # Internet = first row labelled 'internet' (else #2, else #1);
        # TR069 = first labelled 'acs'/'tr069' (else #1).
        def _find_vlan(keywords, fallback_idx):
            for v in vlans:
                lbl = v['label'].lower()
                if any(k in lbl for k in keywords):
                    return v['vlan']
            return vlans[min(fallback_idx, n - 1)]['vlan']
        internet_vlan = _find_vlan(('internet',), 1)
        tr069_vlan = _find_vlan(('acs', 'tr069'), 0)
        acs_url = extra.get('acs_url', '') or 'http://192.168.54.254:7547'
        acs_user = extra.get('acs_user', '') or 'acs'
        acs_pass = extra.get('acs_pass', '') or 'acs'
        traffic_profile = extra.get('traffic_profile', '')
        # WAN config for the internet service
        wan_mode = extra.get('wan_mode', 'bridge')  # bridge|pppoe|dhcp|static
        pppoe_user = extra.get('pppoe_user', '')
        pppoe_pass = extra.get('pppoe_pass', '')
        vlan_profile = extra.get('vlan_profile', '')
        wan_ip_mode = extra.get('wan_ip_mode', '')  # PPPoE|DHCP|STATIC

        # --- Interface section: Nokia ONTs bind every service VLAN to the
        # gemport index named in the OMCI 'service' line below (shared
        # gemport 1 by default). Create exactly the gemports referenced by
        # the rows and point each service-port's vport at its row's gemport —
        # if the OMCI service says 'gemport 1' but the service-port sits on
        # vport 2, the ONT sends that VLAN upstream on gemport 1 where no
        # service-port accepts it, and the VLAN is silently dropped.
        def _gem_idx(v):
            try:
                return int(v['gemport'])
            except (ValueError, TypeError):
                return 1
        sc('sn-bind enable sn')
        gem_ids = []
        for v in vlans:
            g = _gem_idx(v)
            if g not in gem_ids:
                gem_ids.append(g)
        for g in gem_ids:
            sc_tcont(g, '', tcont_profile)
            sc(f'gemport {g} tcont {g}')
            if traffic_profile:
                sc(f'gemport {g} traffic-limit downstream {traffic_profile}')
        # Each VLAN still gets its own service-port — ZTE requires one
        # service-port per VLAN — but the vport must match the OMCI gemport.
        for i, v in enumerate(vlans, 1):
            sc(f'service-port {i} vport {_gem_idx(v)} user-vlan {v["vlan"]} vlan {v["vlan"]}')
        self._send_command(tn, 'exit')
        self._send_command(tn, f'pon-onu-mng {onu_if}')

        # Safe-replace: delete the service names we're about to create plus the
        # legacy 'serviceN'/bare-index names so re-provisioning can't hit
        # error 63869 "Record already exists".
        for v in vlans:
            svc_name = v['label'] or v['vlan']
            self._send_command(tn, f'no service {svc_name}', timeout=10)
        for i in range(1, max(3, n) + 1):
            self._send_command(tn, f'no service service{i}', timeout=10)
            self._send_command(tn, f'no service {i}', timeout=10)
        for nw in range(1, max(3, n) + 1):
            self._send_command(tn, f'no wan {nw}', timeout=10)
            self._send_command(tn, f'no wan-ip {nw}', timeout=10)
            self._send_command(tn, f'no pppoe {nw}', timeout=10)
        import time as _t; _t.sleep(1)

        # Named services — Nokia ONTs bind all services to gemport 1, cos 0
        for v in vlans:
            svc_name = v['label'] or v['vlan']
            sc(f'service {svc_name} gemport {v["gemport"]} cos {v["cos"]} vlan {v["vlan"]}')

        # VEIP is the Nokia ONT's only managed port
        sc('vlan port veip_1 mode hybrid')
        # Explicit per-port VLAN map (eth_0/N, wifi_0/N) — nothing emitted
        # when the map is empty (skip-by-default for Nokia).
        self._emit_port_map(sc_warn, extra)

        # WAN config for the internet service (VEIP — always host 1).
        # Index follows the position of the internet-VLAN row, not a fixed 2.
        internet_idx = next((i for i, v in enumerate(vlans, 1) if v['vlan'] == internet_vlan), 1)
        if wan_mode == 'pppoe' and pppoe_user:
            if vlan_profile:
                sc(f'wan-ip {internet_idx} mode pppoe username {pppoe_user} password {pppoe_pass} vlan-profile {vlan_profile} host 1')
                sc(f'wan-ip {internet_idx} ping-response enable traceroute-response enable')
            else:
                # No vlan-profile — use pppoe nat mode instead
                sc(f'pppoe {internet_idx} nat enable user {pppoe_user} password {pppoe_pass}')
                sc(f'wan {internet_idx} service internet host 1')
        elif wan_mode == 'dhcp' or wan_ip_mode == 'DHCP':
            if vlan_profile:
                sc(f'wan-ip {internet_idx} mode dhcp vlan-profile {vlan_profile} host 1')
                sc(f'wan-ip {internet_idx} ping-response enable traceroute-response enable')
        elif wan_ip_mode == 'STATIC':
            ip_addr = extra.get('ip_address', '')
            subnet = extra.get('subnet_mask', '')
            ip_prof = extra.get('ip_profile', '')
            if ip_prof and vlan_profile:
                sc(f'wan-ip {internet_idx} mode static ip-profile {ip_prof} vlan-profile {vlan_profile} host 1')
            elif ip_addr and vlan_profile:
                sc(f'wan-ip {internet_idx} mode static ip-address {ip_addr} mask {subnet} vlan-profile {vlan_profile} host 1')
            sc(f'wan-ip {internet_idx} ping-response enable traceroute-response enable')

        # TR069 management — Nokia ONTs are ACS-managed; VLAN comes from the
        # row labelled 'acs'/'tr069' (else the first row). 'untag' mode emits
        # 'tr069-mgmt 1 untag' instead of the tag line.
        sc('tr069-mgmt 1 state unlock')
        sc(f'tr069-mgmt 1 acs {acs_url} validate basic username {acs_user} password {acs_pass}')
        if extra.get('tr069_vlan_mode', 'tag') == 'untag':
            sc('tr069-mgmt 1 untag')
        else:
            sc(f'tr069-mgmt 1 tag pri 0 vlan {tr069_vlan}')

        # Web management — Nokia uses security-mgmt port 212, 'web' protocol only
        if extra.get('enable_web', 'true') != '':
            web_port = extra.get('security_web_port', '') or '212'
            sc(f'security-mgmt {web_port} state enable mode forward protocol web')

    def _provision_zte_full(self, tn, sc, sc_warn, sc_tcont, onu_if, pon_if, vlan, tcont_profile, service_name, extra, ssids_list):
        """Extracted verbatim from register_vendor_template's 'zte_full' branch (Finding 5 refactor — behavior-preserving)."""
        primary_vlan = int(extra.get('primary_vlan') or 30)
        secondary_vlan = int(extra.get('secondary_vlan') or 151)
        # Dynamic VLAN list (extra.vlans: [{vlan,label}]) — fallback: primary + secondary.
        # VLAN #1 = internet (iphost 1), sisanya bridge. VLAN ke-3+ tetap diprovision.
        vlans_raw = extra.get('vlans', [])
        if isinstance(vlans_raw, str):
            import json as _j
            try:
                vlans_raw = _j.loads(vlans_raw)
            except Exception:
                vlans_raw = []
        vlans = []
        for v in (vlans_raw if isinstance(vlans_raw, list) else []):
            if not isinstance(v, dict):
                continue
            try:
                vid = int(str(v.get('vlan', '') or '').strip())
            except (ValueError, TypeError):
                continue
            # Skip VLAN duplikat — nama service VLANxxxx akan bentrok (63869)
            if any(x['vlan'] == vid for x in vlans):
                continue
            vlans.append({'vlan': vid, 'label': str(v.get('label', '') or '')})
        if not vlans:
            vlans = [{'vlan': primary_vlan, 'label': 'Internet'},
                     {'vlan': secondary_vlan, 'label': 'Voucher'}]
        primary_vlan = vlans[0]['vlan']
        secondary_vlan = vlans[1]['vlan'] if len(vlans) > 1 else vlans[0]['vlan']
        enable_dual_ssid = extra.get('enable_dual_ssid', 'true') == 'true'
        ssid1_name = extra.get('ssid1_name', '')
        ssid1_pass = extra.get('ssid1_pass', '12345678')
        ssid1_auth = extra.get('ssid1_auth', 'wpa2')
        ssid2_name = extra.get('ssid2_name', '')
        ssid2_pass = extra.get('ssid2_pass', '')
        ssid2_auth = extra.get('ssid2_auth', 'open')
        enable_pppoe = extra.get('enable_pppoe', '') == 'true'
        pppoe_user = extra.get('pppoe_user', '')
        pppoe_pass = extra.get('pppoe_pass', '')
        enable_tr069 = extra.get('enable_tr069', '') == 'true'
        acs_url = extra.get('acs_url', '') or 'http://192.168.54.254:7547'
        acs_user = extra.get('acs_user', '') or 'acs'
        acs_pass = extra.get('acs_pass', '') or 'acs'
        tr069_vlan = int(extra.get('tr069_vlan') or 0)
        enable_firewall = extra.get('enable_firewall', '') == 'true'
        firewall_level = extra.get('firewall_level', 'low')
        traffic_profile = extra.get('traffic_profile', '')
        use_veip = extra.get('use_veip', '') == 'true'
        # TR-069 WAN terpisah: service 'TR069' di iphost dedicated pada tr069_vlan,
        # bukan 'wan 1 service tr069 internet host 1' yang numpang di WAN PPPoE.
        # Hanya mode iphost (ZTE ONU) — VEIP tetap bridge + tr069-mgmt tag.
        tr069_sep = False  # TR-069 dedicated WAN dinonaktifkan — gabung PPPoE (revert)
        # Saat TR-069 terpisah: TR069 di index 1 — konvensi ZTE/Telkom
        # (tr069-mgmt 1 ↔ wan 1), internet geser ke index 2, sisanya bridge.
        svc_items = []
        if tr069_sep:
            svc_items.append(('TR069', tr069_vlan, 'tr069'))
        for i, v in enumerate(vlans):
            tname = f'VLAN{v["vlan"]:04d}' if i == 0 else f'VLAN{v["vlan"]}'
            svc_items.append((tname, v['vlan'], 'internet' if i == 0 else 'bridge'))
        n_all = len(svc_items)
        inet_idx = 2 if tr069_sep else 1  # index service internet/PPPoE

        # Interface config: TCONT, Gemport, Service-port per item
        for i, (tname, vid, _kind) in enumerate(svc_items, 1):
            sc_tcont(i, tname, tcont_profile)
            sc(f'gemport {i} tcont {i}')
            if traffic_profile:
                sc(f'gemport {i} traffic-limit downstream {traffic_profile}')
            sc(f'service-port {i} vport {i} user-vlan {vid} vlan {vid}')
        self._send_command(tn, 'exit')

        # pon-onu-mng config
        self._send_command(tn, f'pon-onu-mng {onu_if}')
        # Safe-replace: delete old service/wan entries to prevent error 63869.
        # Hapus nama service aktual (VLANxxxx/TR069) + legacy serviceN.
        svc_names = [t for t, _, _ in svc_items]
        for sn in svc_names + [f'service{i}' for i in range(1, max(3, n_all) + 1)]:
            self._send_command(tn, f'no service {sn}', timeout=10)
        for nw in range(1, max(3, n_all) + 1):
            self._send_command(tn, f'no wan {nw}', timeout=10)
            self._send_command(tn, f'no wan-ip {nw}', timeout=10)
            self._send_command(tn, f'no pppoe {nw}', timeout=10)
            self._send_command(tn, f'no tr069-mgmt {nw}', timeout=10)
        import time as _t; _t.sleep(1)
        for i, (tname, vid, kind) in enumerate(svc_items, 1):
            if kind in ('tr069', 'internet') and not use_veip:
                sc(f'service {tname} gemport {i} iphost {i} vlan {vid}')
            else:
                sc(f'service {tname} gemport {i} vlan {vid}')
        if use_veip:
            sc('vlan port veip_1 mode hybrid')
            sc('vlan port veip_1 vlan 1')

        # PPPoE first (creates WAN connection) — index mengikuti posisi internet
        if enable_pppoe and pppoe_user and pppoe_pass:
            sc(f'pppoe {inet_idx} nat enable user {pppoe_user} password {pppoe_pass}')

        # WAN service AFTER pppoe so service type is not overridden
        # 'host' hanya valid setelah 'tr069 internet' (hasil probe '?' di OLT).
        # wan-ip mode dhcp = satu-satunya cara enable DHCP di iphost
        # ('iphost' standalone tidak ada di firmware ini).
        if tr069_sep:
            sc('ip-host 1 dhcp-enable enable ping-response disable traceroute-response disable')
            sc('wan 1 service tr069')
            sc(f'wan {inet_idx} service internet host {inet_idx}')
        elif enable_tr069:
            sc('wan 1 service tr069 internet host 1')
        else:
            sc('wan 1 service internet host 1')

        # ETH port VLAN tagging — use lan_vlans if provided, else default to primary_vlan
        lan_vlans_raw = extra.get('lan_vlans', '[]')
        if isinstance(lan_vlans_raw, str):
            import json as _json_ssid
            lan_vlans = _json_ssid.loads(lan_vlans_raw) if lan_vlans_raw else []
        else:
            lan_vlans = lan_vlans_raw or []
        for eth_port in range(1, 5):
            port_vlan = lan_vlans[eth_port - 1] if eth_port - 1 < len(lan_vlans) and lan_vlans[eth_port - 1] else primary_vlan
            sc_warn(f'vlan port eth_0/{eth_port} mode tag vlan {port_vlan}')

        # WiFi VLAN tagging — use per-SSID VLAN from ssids_list if provided
        for s in ssids_list:
            if s.get('name') and s.get('vlan'):
                wp = s.get('port', 'wifi_0/1')
                sc_warn(f'vlan port {wp} mode tag vlan {s["vlan"]}')
        # Default: tag wifi_0/1 and wifi_0/5 to primary_vlan if no per-SSID VLAN
        if not any(s.get('vlan') for s in ssids_list if s.get('name')):
            sc_warn(f'vlan port wifi_0/1 mode tag vlan {primary_vlan}')  # 2.4GHz
            sc_warn(f'vlan port wifi_0/5 mode tag vlan {primary_vlan}')  # 5GHz
            if enable_dual_ssid:
                sc_warn(f'vlan port wifi_0/2 mode tag vlan {secondary_vlan}')  # 2.4GHz guest

        # Firewall
        if enable_firewall:
            sc(f'firewall enable level {firewall_level} anti-hack disable')

        # TR069 — index tr069-mgmt mengikuti index WAN yang membawa tr069:
        # separate → tr069_idx (iphost dedicated), gabungan → 1 (numpang PPPoE)
        if enable_tr069:
            tm = 1
            sc(f'tr069-mgmt {tm} state unlock')
            sc(f'tr069-mgmt {tm} acs {acs_url} validate basic username {acs_user} password {acs_pass}')
            tr069_vlan_mode = extra.get('tr069_vlan_mode', 'untag')
            if (tr069_sep or (tr069_vlan_mode == 'tag' and tr069_vlan)) and tr069_vlan:
                sc(f'tr069-mgmt {tm} tag pri 0 vlan {tr069_vlan}')
            else:
                sc(f'tr069-mgmt {tm} untag')

        # Security management (enable remote access: web ftp telnet ssh https snmp tr069)
        sc('security-mgmt 1 state enable mode forward protocol web ftp telnet ssh https snmp tr069')

    def _provision_zte_single(self, tn, sc, sc_warn, sc_tcont, onu_if, pon_if, vlan, tcont_profile, service_name, extra, ssids_list):
        """Extracted verbatim from register_vendor_template's 'zte_single' branch (Finding 5 refactor — behavior-preserving)."""
        ssid_name = extra.get('ssid_name', '')
        ssid_pass = extra.get('ssid_pass', '')
        ssid_auth = extra.get('ssid_auth', 'wpa2')
        enable_pppoe = extra.get('enable_pppoe', '') == 'true'
        pppoe_user = extra.get('pppoe_user', '')
        pppoe_pass = extra.get('pppoe_pass', '')
        enable_tr069 = extra.get('enable_tr069', '') == 'true'
        acs_url = extra.get('acs_url', '') or 'http://192.168.54.254:7547'
        acs_user = extra.get('acs_user', '') or 'acs'
        acs_pass = extra.get('acs_pass', '') or 'acs'
        tr069_vlan = int(extra.get('tr069_vlan') or 0)
        enable_firewall = extra.get('enable_firewall', '') == 'true'
        firewall_level = extra.get('firewall_level', 'low')
        traffic_profile = extra.get('traffic_profile', '')
        use_veip = extra.get('use_veip', '') == 'true'
        # TR-069 WAN terpisah: service 'TR069' di iphost 2 pada tr069_vlan,
        # bukan 'wan 1 service tr069 internet host 1' yang numpang di WAN PPPoE.
        tr069_sep = False  # TR-069 dedicated WAN dinonaktifkan — gabung PPPoE (revert)

        # Saat TR-069 terpisah: TR069 di index 1 (tr069-mgmt 1 ↔ wan 1),
        # INTERNET geser ke index 2.
        if tr069_sep:
            sc_tcont(1, 'TR069', tcont_profile)
            sc('gemport 1 tcont 1')
            if traffic_profile:
                sc(f'gemport 1 traffic-limit downstream {traffic_profile}')
            sc(f'service-port 1 vport 1 user-vlan {tr069_vlan} vlan {tr069_vlan}')
            sc_tcont(2, service_name, tcont_profile)
            sc('gemport 2 tcont 2')
            if traffic_profile:
                sc(f'gemport 2 traffic-limit downstream {traffic_profile}')
            sc(f'service-port 2 vport 2 user-vlan {vlan} vlan {vlan}')
        else:
            sc_tcont(1, service_name, tcont_profile)
            sc('gemport 1 tcont 1')
            if traffic_profile:
                sc(f'gemport 1 traffic-limit downstream {traffic_profile}')
            sc(f'service-port 1 vport 1 user-vlan {vlan} vlan {vlan}')
        self._send_command(tn, 'exit')
        self._send_command(tn, f'pon-onu-mng {onu_if}')
        # Safe-replace: delete old service entries to prevent error 63869
        self._send_command(tn, 'no service INTERNET', timeout=10)
        self._send_command(tn, 'no service TR069', timeout=10)
        self._send_command(tn, 'no service service1', timeout=10)
        self._send_command(tn, 'no service service2', timeout=10)
        for nw in (1, 2):
            self._send_command(tn, f'no wan {nw}', timeout=10)
            self._send_command(tn, f'no wan-ip {nw}', timeout=10)
            self._send_command(tn, f'no pppoe {nw}', timeout=10)
            self._send_command(tn, f'no tr069-mgmt {nw}', timeout=10)
        import time as _t; _t.sleep(1)
        if tr069_sep:
            sc(f'service TR069 gemport 1 iphost 1 vlan {tr069_vlan}')
            sc(f'service INTERNET gemport 2 iphost 2 vlan {vlan}')
        elif use_veip:
            sc(f'service INTERNET gemport 1 vlan {vlan}')
            sc('vlan port veip_1 mode hybrid')
            sc('vlan port veip_1 vlan 1')
        else:
            sc(f'service INTERNET gemport 1 iphost 1 vlan {vlan}')

        # PPPoE first (creates WAN connection) — index mengikuti posisi internet
        if enable_pppoe and pppoe_user and pppoe_pass:
            sc(f'pppoe {2 if tr069_sep else 1} nat enable user {pppoe_user} password {pppoe_pass}')

        # WAN service AFTER pppoe so service type is not overridden
        # wan-ip mode dhcp = satu-satunya cara enable DHCP di iphost.
        if tr069_sep:
            sc('ip-host 1 dhcp-enable enable ping-response disable traceroute-response disable')
            sc('wan 1 service tr069')
            sc('wan 2 service internet host 2')
        elif enable_tr069:
            sc('wan 1 service tr069 internet host 1')
        else:
            sc('wan 1 service internet host 1')

        # ETH port VLAN
        sc_warn(f'vlan port eth_0/1 mode hybrid def-vlan {vlan}')
        sc_warn(f'vlan port eth_0/2 mode hybrid def-vlan {vlan}')
        sc_warn(f'vlan port eth_0/3 mode hybrid def-vlan {vlan}')
        sc_warn(f'vlan port eth_0/4 mode hybrid def-vlan {vlan}')

        # WiFi VLAN tagging (non-fatal: wifi port may not exist in ONU type)
        if ssid_name:
            sc_warn(f'vlan port wifi_0/1 mode tag vlan {vlan}')

        # Firewall
        if enable_firewall:
            sc(f'firewall enable level {firewall_level} anti-hack disable')

        # TR069 — index tr069-mgmt mengikuti index WAN tr069 (2 saat separate)
        if enable_tr069:
            tm = 1
            sc(f'tr069-mgmt {tm} state unlock')
            sc(f'tr069-mgmt {tm} acs {acs_url} validate basic username {acs_user} password {acs_pass}')
            tr069_vlan_mode = extra.get('tr069_vlan_mode', 'untag')
            if (tr069_sep or (tr069_vlan_mode == 'tag' and tr069_vlan)) and tr069_vlan:
                sc(f'tr069-mgmt {tm} tag pri 0 vlan {tr069_vlan}')
            else:
                sc(f'tr069-mgmt {tm} untag')

        # Security management (enable remote access: web ftp telnet ssh https snmp tr069)
        sc('security-mgmt 1 state enable mode forward protocol web ftp telnet ssh https snmp tr069')

    def _provision_huawei_full(self, tn, sc, sc_warn, sc_tcont, onu_if, pon_if, vlan, tcont_profile, service_name, extra, ssids_list):
        """Extracted verbatim from register_vendor_template's 'huawei_full' branch (Finding 5 refactor — behavior-preserving)."""
        vlan_profile = extra.get('vlan_profile', 'genieacs')
        # Dynamic VLAN list from extra.vlans (array of {vlan, label})
        # Backward compat: if no vlans list, build from old mgmt/internet/voip fields
        vlans_raw = extra.get('vlans', [])
        if not vlans_raw:
            vlans_raw = [
                {'vlan': extra.get('mgmt_vlan', 1010), 'label': 'Mgmt'},
                {'vlan': extra.get('internet_vlan', 30), 'label': 'Internet'},
                {'vlan': extra.get('voip_vlan', 151), 'label': 'VoIP'},
            ]
        vlans_raw = _dedupe_vlan_rows(vlans_raw)
        # sn-bind enable sn
        sc('sn-bind enable sn')
        # Single TCONT/GEM — all service-ports share vport 1
        sc_tcont(1, '', tcont_profile)
        sc('gemport 1 tcont 1')
        for idx, v in enumerate(vlans_raw, 1):
            vid = v.get('vlan', v) if isinstance(v, dict) else v
            sc(f'service-port {idx} vport 1 user-vlan {vid} vlan {vid}')
        self._send_command(tn, 'exit')
        self._send_command(tn, f'pon-onu-mng {onu_if}')
        # Service binding — no VLAN in service definition (matching running-config)
        sc('service ServiceONU1 gemport 1')
        # WAN IP via DHCP with VLAN profile (GenieACS manages TR069)
        sc(f'wan-ip 1 mode dhcp vlan-profile {vlan_profile} host 1')

    def _provision_zte_multi(self, tn, sc, sc_warn, sc_tcont, onu_if, pon_if, vlan, tcont_profile, service_name, extra, ssids_list):
        """Extracted verbatim from register_vendor_template's 'zte_multi' branch (Finding 5 refactor — behavior-preserving)."""
        # Multi-service WAN config (matching r-config CLI output exactly)
        # Service types: internet, tr069, iptv, bridge
        # TR069 service type: wan-ip mode dhcp with VLAN profile + separate tr069-mgmt config
        # WAN modes: wan (WAN-IP), nat (PPPoE NAT), webpage (setup via ONT)
        import json as _json
        services_raw = extra.get('services', '[]')
        if isinstance(services_raw, str):
            services = _json.loads(services_raw)
        else:
            services = services_raw
        services = [s for s in services if s.get('enabled')]
        # TR069 di index 1 (tr069-mgmt 1 ↔ wan 1 konvensi ZTE)
        services = sorted(services, key=lambda s: 0 if s.get('service_type') == 'tr069' else 1)

        # Per-service download/upload profiles (fallback to global)
        # `extra.get(..., '')` already supplies its own empty-string default —
        # the previous `or traffic_profile` fallback referenced a name that
        # was never defined in this method's scope (a pre-existing bug,
        # preserved as-is by the Finding 5 refactor and now fixed on its
        # own: it raised NameError whenever extra['traffic_profile'] was
        # empty/missing instead of just leaving the download limit unset).
        global_download = extra.get('traffic_profile', '')
        global_upload = tcont_profile

        # Determine if any non-bridge service exists (for firewall/security-mgmt)
        has_non_bridge = any(s.get('service_type', 'internet') != 'bridge' for s in services)
        # Determine if TR069 profile is enabled
        tr069_enabled = extra.get('enable_tr069') == 'true'

        # Phase 1: Interface config — TCONT, Gemport, Service-port per service
        for idx, svc in enumerate(services):
            n = idx + 1
            svc_vlans = svc.get('vlans', [])
            primary_vlan = int(svc_vlans[0]) if svc_vlans else vlan
            svc_type = svc.get('service_type', 'internet')
            # Service name: simple "service{N}" matching r-config output
            svc_name = f'service{n}'
            # Upload profile (TCONT) — per-service or global
            up_profile = svc.get('profile_upload', '') or global_upload
            down_profile = svc.get('profile_download', '') or global_download
            sc(f'tcont {n} name {svc_name} profile {up_profile}')
            sc(f'gemport {n} tcont {n}')
            if down_profile:
                sc(f'gemport {n} traffic-limit downstream {down_profile}')
            # IPTV: service-port uses MVLAN as VLAN (not selected VLAN)
            if svc_type == 'iptv':
                mvlan = int(svc.get('mvlan') or 0)
                if mvlan:
                    sc(f'service-port {n} vport {n} user-vlan {mvlan} vlan {mvlan}')
                else:
                    sc(f'service-port {n} vport {n} user-vlan {primary_vlan} vlan {primary_vlan}')
            else:
                vlan_mode = svc.get('vlan_mode', 'tag')
                cvlan_val = int(svc.get('cvlan') or 0)
                if vlan_mode == 'qinq' and cvlan_val:
                    sc(f'service-port {n} vport {n} user-vlan {cvlan_val} vlan {primary_vlan} QinQ')
                elif vlan_mode == 'untag':
                    sc(f'service-port {n} vport {n} untag')
                else:
                    sc(f'service-port {n} vport {n} user-vlan {primary_vlan} vlan {primary_vlan}')
        self._send_command(tn, 'exit')  # exit ONU interface

        # Phase 2: pon-onu-mng config
        self._send_command(tn, f'pon-onu-mng {onu_if}')
        use_veip = extra.get('use_veip', '') == 'true'
        for idx, svc in enumerate(services):
            n = idx + 1
            svc_vlans = svc.get('vlans', [])
            primary_vlan = int(svc_vlans[0]) if svc_vlans else vlan
            svc_type = svc.get('service_type', 'internet')
            wan_mode = svc.get('wan_mode', 'webpage')
            wan_ip_mode = svc.get('wan_ip_mode', 'PPPoE')
            vlan_profile = svc.get('vlan_profile', '')
            username = svc.get('username', '')
            password = svc.get('password', '')
            svc_name = f'service{n}'

            # Calculate VLAN for service definition
            if svc_type == 'iptv':
                mvlan = int(svc.get('mvlan') or 0)
                svc_vlan_for_service = mvlan if mvlan else primary_vlan
            else:
                svc_vlan_for_service = primary_vlan

            # VLAN mode handling for service definition
            svc_vlan_mode = svc.get('vlan_mode', 'tag')
            svc_cvlan = int(svc.get('cvlan') or 0)
            if svc_vlan_mode == 'untag':
                vlan_suffix = ''
            elif svc_vlan_mode == 'qinq' and svc_cvlan:
                vlan_suffix = f' vlan {svc_vlan_for_service} cvlan {svc_cvlan}'
            else:
                vlan_suffix = f' vlan {svc_vlan_for_service}'

            # Service definition — services with WAN-IP/PPPoE need iphost, bridge/iptv don't
            needs_iphost = (not use_veip) and (svc_type == 'tr069' or (svc_type == 'internet' and wan_mode in ('nat', 'wan')))
            if needs_iphost:
                sc(f'service {svc_name} gemport {n} iphost {n}{vlan_suffix}')
            elif not use_veip and n == 1:
                sc(f'service {svc_name} gemport {n} iphost 1{vlan_suffix}')
            else:
                sc(f'service {svc_name} gemport {n}{vlan_suffix}')

            # WAN config based on service type and wan_mode
            if svc_type == 'bridge':
                # Bridge: no wan-ip, but apply VLAN to ETH ports so traffic flows
                if not use_veip and not (svc_vlan_mode == 'untag' and not svc_vlans):
                    for eth_port in (1, 2, 3, 4):
                        sc_warn(f'vlan port eth_0/{eth_port} mode hybrid def-vlan {svc_vlan_for_service}')
            elif svc_type == 'tr069':
                if not use_veip:
                    # Separated TR-069 WAN: dedicated iphost + DHCP via ip-host
                    sc(f'ip-host {n} dhcp-enable enable ping-response disable traceroute-response disable')
                    sc(f'wan {n} service tr069')
                elif vlan_profile:
                    sc(f'wan-ip {n} mode dhcp vlan-profile {vlan_profile} host {n}')
                    sc(f'wan-ip {n} ping-response enable traceroute-response enable')
            elif svc_type == 'internet' and wan_mode == 'nat':
                # PPPoE NAT
                if username:
                    sc(f'pppoe {n} nat enable user {username} password {password}')
                    sc(f'wan {n} service internet host {n}')
            elif svc_type == 'internet' and wan_mode == 'wan':
                if wan_ip_mode == 'PPPoE' and username:
                    sc(f'wan-ip {n} mode pppoe username {username} password {password} vlan-profile {vlan_profile} host {n}')
                    sc(f'wan-ip {n} ping-response enable traceroute-response enable')
                elif wan_ip_mode == 'DHCP':
                    sc(f'wan-ip {n} mode dhcp vlan-profile {vlan_profile} host {n}')
                    sc(f'wan-ip {n} ping-response enable traceroute-response enable')
                elif wan_ip_mode == 'STATIC':
                    ip_addr = svc.get('ip_address', '')
                    subnet_mask = svc.get('subnet_mask', '')
                    ip_profile = svc.get('ip_profile', '')
                    if ip_profile:
                        sc(f'wan-ip {n} mode static ip-profile {ip_profile} vlan-profile {vlan_profile} host {n}')
                    elif ip_addr:
                        sc(f'wan-ip {n} mode static ip-address {ip_addr} mask {subnet_mask} vlan-profile {vlan_profile} host {n}')
                    sc(f'wan-ip {n} ping-response enable traceroute-response enable')
            # webpage mode = setup via ONT — no wan-ip command

        # VEIP config (only for non-ZTE ONUs)
        if use_veip:
            sc('vlan port veip_1 mode hybrid')
            sc('vlan port veip_1 vlan 1')

        # LAN port VLAN tagging — use lan_vlans if provided, else auto-tag from services
        lan_vlans_raw = extra.get('lan_vlans', '[]')
        if isinstance(lan_vlans_raw, str):
            import json as _json_ssid
            lan_vlans = _json_ssid.loads(lan_vlans_raw) if lan_vlans_raw else []
        else:
            lan_vlans = lan_vlans_raw or []
        if lan_vlans:
            for eth_port in range(1, 5):
                port_vlan = lan_vlans[eth_port - 1] if eth_port - 1 < len(lan_vlans) and lan_vlans[eth_port - 1] else None
                if port_vlan:
                    sc_warn(f'vlan port eth_0/{eth_port} mode tag vlan {port_vlan}')
        else:
            # Auto-tag: ETH port N → service N VLAN — skip tr069 (mgmt, bukan LAN)
            for idx, svc in enumerate([s for s in services if s.get('service_type') != 'tr069']):
                n = idx + 1
                if n <= 4:
                    svc_vlans = svc.get('vlans', [])
                    pv = int(svc_vlans[0]) if svc_vlans else vlan
                    svc_type = svc.get('service_type', 'internet')
                    untagged = svc.get('vlan_mode') == 'untag' and not svc_vlans
                    if svc_type != 'bridge' and not untagged:  # bridge already tagged above
                        sc_warn(f'vlan port eth_0/{n} mode tag vlan {pv}')

        # WiFi VLAN tagging — per-SSID VLAN from ssids_list
        for s in ssids_list:
            if s.get('name') and s.get('vlan'):
                wp = s.get('port', 'wifi_0/1')
                sc_warn(f'vlan port {wp} mode tag vlan {s["vlan"]}')

        # Global: firewall + security-mgmt (only if non-bridge service exists)
        if has_non_bridge:
            sc('firewall enable level low')
            sc('security-mgmt 1 state enable mode forward protocol web ftp telnet ssh https snmp tr069')

        # TR069 management (if TR069 profile enabled globally)
        # Index tr069-mgmt mengikuti index WAN tr069 (service bertipe 'tr069')
        if tr069_enabled:
            tm_idx = 1
            sc(f'tr069-mgmt {tm_idx} state unlock')
            acs_url = extra.get('acs_url', '') or 'http://192.168.54.254:7547'
            acs_user = extra.get('acs_user', '') or 'acs'
            acs_pass = extra.get('acs_pass', '') or 'acs'
            sc(f'tr069-mgmt {tm_idx} acs {acs_url} validate basic username {acs_user} password {acs_pass}')
            tr069_vlan = extra.get('tr069_vlan', '') or extra.get('acs_vlan', '')
            if not tr069_vlan:
                _t69 = next((sv for sv in services if sv.get('service_type') == 'tr069'), None)
                if _t69 and _t69.get('vlans'):
                    tr069_vlan = str(_t69['vlans'][0])
            tr069_vlan_mode = extra.get('tr069_vlan_mode', 'tag')
            if tr069_vlan and tr069_vlan_mode == 'tag':
                sc(f'tr069-mgmt {tm_idx} tag pri 0 vlan {tr069_vlan}')
            else:
                sc(f'tr069-mgmt {tm_idx} untag')


    def _emit_port_map(self, sc_warn, extra):
        """Emit per-port 'vlan port' commands from extra.port_map.

        Entries: [{port, mode, vlan?}] — port ∈ eth_0/N | wifi_0/N | veip_1,
        mode ∈ skip|tag|untag|trunk|hybrid (vlan required for tag/hybrid).
        'skip' and invalid entries emit nothing. Returns the set of ports
        covered by the map (so callers can skip auto-tagging them).

        port_map may arrive as a list or a JSON-encoded string (same
        dual-format as lan_vlans/services)."""
        import json as _j
        import re as _re
        pm = extra.get('port_map', [])
        if isinstance(pm, str):
            try:
                pm = _j.loads(pm) if pm else []
            except Exception:
                pm = []
        if not isinstance(pm, list):
            return set()
        port_re = _re.compile(r'^(eth|wifi)_0/\d+$|^veip_1$')
        modes = {'skip', 'tag', 'untag', 'trunk', 'hybrid'}
        covered = set()
        for entry in pm:
            if not isinstance(entry, dict):
                continue
            p = str(entry.get('port', '') or '')
            m = str(entry.get('mode', '') or '').lower()
            if not port_re.match(p) or m not in modes:
                logger.warning(f"[_emit_port_map] skipping invalid port_map entry: {entry!r}")
                continue
            covered.add(p)
            if m == 'skip':
                continue
            if m == 'tag' or m == 'hybrid':
                v = str(entry.get('vlan', '') or '').strip()
                try:
                    v = str(int(v))
                except (ValueError, TypeError):
                    continue
                if m == 'tag':
                    sc_warn(f'vlan port {p} mode tag vlan {v}')
                else:
                    sc_warn(f'vlan port {p} mode hybrid def-vlan {v}')
            elif m == 'untag':
                sc_warn(f'vlan port {p} mode untag')
            elif m == 'trunk':
                sc_warn(f'vlan port {p} mode trunk')
        return covered

    def register_unified(self, frame, slot, port, onu_id, serial, onu_type,
                         tcont_profile, services, use_veip=None,
                         traffic_profile='', sla_profile='', wifi_config=None,
                         tr069_config=None, name='', description='',
                         extra=None, is_epon=False, skip_registration=False):
        """Unified ONU registration — works for all vendors.
        
        Args:
            services: list of dicts, each with:
                - service_type: 'internet'|'iptv'|'tr069'|'bridge'
                - vlan: int (primary VLAN)
                - wan_mode: 'bridge'|'nat'|'wan' (default: 'bridge')
                - wan_ip_mode: 'PPPoE'|'DHCP'|'STATIC' (when wan_mode='wan')
                - pppoe_user, pppoe_pass: PPPoE credentials (when wan_mode='nat' or wan_ip_mode='PPPoE')
                - vlan_profile: str (wan-ip profile name for DHCP/PPPoE/STATIC)
                - mvlan: int (multicast VLAN for IPTV)
                - ip_address, subnet_mask: for STATIC mode
                - ip_profile: wan-ip profile name for STATIC mode
            use_veip: bool or None (None = auto-detect from SN: ZTE→False, non-ZTE→True)
            wifi_config: dict with ssid1_name, ssid1_pass, ssid1_auth, ssid2_name, ssid2_pass, ssid2_auth
            tr069_config: dict with acs_url, acs_user, acs_pass, tr069_vlan, tr069_vlan_mode
            skip_registration: if True, skip ONU registration (SNMP already did it) — only configure services
        """
        # Defense-in-depth: routes_onu.py already sanitizes this payload at
        # the HTTP boundary, but re-validate here too in case this method is
        # ever called from another path — every value below eventually lands
        # in an f-string CLI command sent over Telnet, and each command is
        # one line, so an unsanitized newline lets a caller smuggle in a
        # second, arbitrary command.
        try:
            name = sanitize_cli_text(name, 'name', max_len=64)
            description = sanitize_cli_text(description, 'description', max_len=128)
            serial = sanitize_cli_text(serial, 'serial', max_len=32)
            onu_type = sanitize_cli_text(onu_type, 'onu_type', max_len=32, default='All')
            tcont_profile = sanitize_cli_text(tcont_profile, 'tcont_profile', max_len=32)
            traffic_profile = sanitize_cli_text(traffic_profile, 'traffic_profile', max_len=32)
            sla_profile = sanitize_cli_text(sla_profile, 'sla_profile', max_len=32)
            wifi_config = sanitize_cli_dict(wifi_config) if wifi_config else wifi_config
            tr069_config = sanitize_cli_dict(tr069_config) if tr069_config else tr069_config
            extra = sanitize_cli_dict(extra) if extra else {}
            services = [sanitize_cli_dict(s) if isinstance(s, dict) else s for s in services] if services else services
        except CliValidationError as e:
            return False, f'Invalid input: {e}'

        # TR069 di index 1 (tr069-mgmt 1 ↔ wan 1 konvensi ZTE)
        if services:
            services = sorted(services, key=lambda s: 0 if s.get('service_type') == 'tr069' else 1)
        extra = extra or {}
        # Nokia ONT style — named services sharing gemport 1, security-mgmt
        # web-port variant. Nokia ONTs are VEIP-based, so force VEIP on.
        ont_style = str(extra.get('ont_style') or '').lower()
        is_nokia = ont_style == 'nokia'
        # Auto-detect VEIP
        if use_veip is None:
            use_veip = not (serial or '').upper().startswith('ZTEG')
        if is_nokia:
            use_veip = True

        tn = self._connect()
        if not tn:
            return False, 'Telnet connection failed'
        try:
            import time
            onu_prefix = 'epon-onu' if is_epon else 'gpon-onu'
            olt_prefix = 'epon-olt' if is_epon else 'gpon-olt'
            onu_if = f'{onu_prefix}_{frame}/{slot}/{port}:{onu_id}'
            pon_if = f'{olt_prefix}_{frame}/{slot}/{port}'

            last_err = None
            registered_here = False   # True setelah 'onu N type ... sn ...' sukses di sesi ini
            def sc(cmd):
                nonlocal last_err
                out, err = self._send_cmd_check(tn, cmd, timeout=10)
                safe_cmd = _mask_cli_secrets(cmd)
                if err:
                    logger.warning(f"[register_unified] CMD FAIL: '{safe_cmd}' -> {err}")
                    last_err = err
                else:
                    logger.info(f"[register_unified] CMD OK: '{safe_cmd}'")

            def sc_warn(cmd):
                out, err = self._send_cmd_check(tn, cmd, timeout=10)
                safe_cmd = _mask_cli_secrets(cmd)
                if err:
                    logger.warning(f"[register_unified] WARN: '{safe_cmd}' -> {err}")
                else:
                    logger.info(f"[register_unified] CMD OK: '{safe_cmd}'")

            # Helper: TCONT with profile fallback
            def sc_tcont(tcont_id, svc_name, profile):
                if profile and profile != 'default':
                    _, e1 = self._send_cmd_check(tn, f'tcont {tcont_id} name {svc_name} profile {profile}', timeout=10)
                    if not e1:
                        logger.info(f"[register_unified] CMD OK: tcont {tcont_id} profile {profile}")
                        return
                    _, e2 = self._send_cmd_check(tn, f'tcont {tcont_id} profile {profile}', timeout=10)
                    if not e2:
                        logger.info(f"[register_unified] CMD OK: tcont {tcont_id} profile {profile} (no name)")
                        return
                    logger.warning(f"[register_unified] TCONT profile '{profile}' not found, falling back to 'default'")
                _, e3 = self._send_cmd_check(tn, f'tcont {tcont_id} name {svc_name} profile default', timeout=10)
                if e3:
                    _, e4 = self._send_cmd_check(tn, f'tcont {tcont_id} profile default', timeout=10)
                    if e4:
                        logger.warning(f"[register_unified] CMD FAILED: tcont {tcont_id} profile default -> {e4}")
                        last_err = e4
                    else:
                        logger.info(f"[register_unified] CMD OK: tcont {tcont_id} profile default (no name)")
                else:
                    logger.info(f"[register_unified] CMD OK: tcont {tcont_id} profile default")

            # Step 1: Enter config
            self._send_command(tn, 'end')
            self._send_command(tn, 'configure terminal')

            # Step 2: Register ONU on PON interface (skip if SNMP already registered)
            if not skip_registration:
                _, err = self._send_cmd_check(tn, f'interface {pon_if}')
                if err:
                    self._send_command(tn, 'end'); tn.close()
                    return False, f'PON interface error: {err}'

                if is_epon and (not serial or serial.startswith('EPON-')):
                    _, err = self._send_cmd_check(tn, f'onu {onu_id} type {onu_type}')
                elif is_epon:
                    _, err = self._send_cmd_check(tn, f'onu {onu_id} type {onu_type} mac {_format_epon_mac(serial)}')
                else:
                    _, err = self._send_cmd_check(tn, f'onu {onu_id} type {onu_type} sn {serial}')
                if err:
                    self._send_command(tn, 'end'); tn.close()
                    return False, f'Registration failed: {err}'
                registered_here = True
                self._send_command(tn, 'exit')
            else:
                logger.info(f"[register_unified] skip_registration=True — ONU already registered via SNMP, configuring services only")

            if is_epon:
                # EPON ONUs are managed via ZTE ExtOAM ('pon-onu-mng'), not GPON OMCI.
                # The service/tcont/gemport/wan-ip/pppoe/tr069-mgmt config below is
                # GPON-only and would only produce CLI errors on EPON. Set name/description
                # via 'property description' and apply a basic bridge service instead.
                time.sleep(2)
                _, err = self._send_cmd_check(tn, f'interface {onu_if}')
                if err:
                    self._send_command(tn, 'end'); tn.close()
                    return True, f'ONU registered but basic service skipped (interface not ready)'
                if name or description:
                    self._send_cmd_check(tn, f'property description $${name or ""}$${description or ""}')
                # EPON: attach SLA profile for speed limiting
                if sla_profile:
                    self._send_cmd_check(tn, f'sla-profile {sla_profile} vport 1')
                svc_vlan = int(services[0].get('vlan', 100)) if services else 100
                self._send_cmd_check(tn, f'service-port 1 vport 1 user-vlan {svc_vlan} vlan {svc_vlan}')
                self._send_command(tn, 'exit')
                self._send_command(tn, 'end')
                tn.close()
                return True, (f'ONU {frame}/{slot}/{port}:{onu_id} registered with basic bridge service '
                              f'(VLAN {svc_vlan}). EPON uses ExtOAM management, not OMCI — WiFi/PPPoE/TR069/'
                              f'VEIP service config requested is GPON-only and was not applied.')

            # Step 2b: Ensure WiFi UNI ports exist if WiFi config provided
            # Parse dynamic SSID list from wifi_config.ssids or fall back to old fields
            import json as _json_pw
            pw_ssids_raw = wifi_config.get('ssids', '[]') if wifi_config else '[]'
            if isinstance(pw_ssids_raw, str):
                pw_ssids = _json_pw.loads(pw_ssids_raw) if pw_ssids_raw else []
            else:
                pw_ssids = pw_ssids_raw or []
            # Backward compat: build from old ssid1/ssid2 fields
            if not pw_ssids and wifi_config:
                if wifi_config.get('ssid1_name'):
                    pw_ssids.append({'port': 'wifi_0/1', 'name': wifi_config.get('ssid1_name', ''),
                                    'pass': wifi_config.get('ssid1_pass', ''), 'auth': wifi_config.get('ssid1_auth', 'wpa2'),
                                    'vlan': '', 'enabled': True, 'hidden': False})
                if wifi_config.get('ssid2_name'):
                    pw_ssids.append({'port': 'wifi_0/5', 'name': wifi_config.get('ssid2_name', ''),
                                    'pass': wifi_config.get('ssid2_pass', ''), 'auth': wifi_config.get('ssid2_auth', 'wpa2'),
                                    'vlan': '', 'enabled': True, 'hidden': False})
            pw_needs_wifi = any(s.get('name') for s in pw_ssids)
            if pw_needs_wifi:
                self._send_command(tn, 'pon')
                pw_ports = set()
                for s in pw_ssids:
                    if s.get('name'):
                        pw_ports.add(s.get('port', 'wifi_0/1'))
                pw_ports.update(['wifi_0/1', 'wifi_0/2', 'wifi_0/5', 'wifi_0/6'])
                for wp in sorted(pw_ports, key=lambda p: int(p.split('/')[-1])):
                    self._send_cmd_check(tn, f'onu-type-if {onu_type} {wp}', timeout=10)
                self._send_command(tn, 'exit')

            # Step 3: Wait for ONU init
            time.sleep(2)

            # Step 4: Enter ONU interface — TCONT + GEM + service-port
            _, err = self._send_cmd_check(tn, f'interface {onu_if}')
            if err:
                self._send_command(tn, 'end'); tn.close()
                return True, f'ONU registered but config skipped (interface not ready)'

            if name:
                sc(f'name {name}')
            if description:
                sc(f'description {description}')
            if traffic_profile:
                pass  # applied per-gemport below

            for idx, svc in enumerate(services):
                n = idx + 1
                svc_vlan = int(svc.get('vlan', 100))
                svc_name = f'service{n}'
                tcont = tcont_profile
                down_profile = svc.get('traffic_profile', '') or traffic_profile

                # Cleanup existing entries to prevent "already existed" errors on re-provision
                self._send_command(tn, f'no service-port {n}', timeout=5)
                self._send_command(tn, f'no gemport {n}', timeout=5)
                self._send_command(tn, f'no tcont {n}', timeout=5)

                # Nokia ONTs share gemport 1/tcont 1 across all services —
                # only the first iteration creates them; later services still
                # get their own service-port (one per VLAN, per ZTE).
                if not (is_nokia and n > 1):
                    sc_tcont(n, svc_name, tcont)
                    sc(f'gemport {n} tcont {n}')
                    if down_profile:
                        sc(f'gemport {n} traffic-limit downstream {down_profile}')

                svc_type = svc.get('service_type', 'internet')
                vlan_mode = svc.get('vlan_mode', 'tag')
                cvlan = int(svc.get('cvlan') or 0)
                # Nokia OMCI binds every service to gemport 1 — the vport must
                # match or the VLAN is dropped upstream.
                vport = 1 if is_nokia else n
                if svc_type == 'iptv':
                    mvlan = int(svc.get('mvlan') or 0)
                    sc(f'service-port {n} vport {vport} user-vlan {mvlan or svc_vlan} vlan {mvlan or svc_vlan}')
                elif vlan_mode == 'qinq' and cvlan:
                    sc(f'service-port {n} vport {vport} user-vlan {cvlan} vlan {svc_vlan} QinQ')
                elif vlan_mode == 'untag':
                    sc(f'service-port {n} vport {vport} untag')
                else:
                    sc(f'service-port {n} vport {vport} user-vlan {svc_vlan} vlan {svc_vlan}')

            self._send_command(tn, 'exit')

            # Step 5: pon-onu-mng config
            self._send_command(tn, f'pon-onu-mng {onu_if}')

            # Safe-replace: clean up any existing ONU-side service entries to prevent
            # error 63869 "Record already exists" when re-provisioning
            for idx, svc in enumerate(services):
                n = idx + 1
                svc_name = f'service{n}'
                self._send_command(tn, f'no service {svc_name}', timeout=10)
                # Nokia style uses custom service names — delete the name we're
                # about to create too, so re-provisioning can't hit "already exists".
                if is_nokia and svc.get('name'):
                    self._send_command(tn, f'no service {svc["name"]}', timeout=10)
                self._send_command(tn, f'no wan {n}', timeout=10)
                self._send_command(tn, f'no wan-ip {n}', timeout=10)
                self._send_command(tn, f'no pppoe {n}', timeout=10)
            time.sleep(1)  # Brief pause for OLT to process OMCI deletions

            has_non_bridge = False
            for idx, svc in enumerate(services):
                n = idx + 1
                svc_vlan = int(svc.get('vlan', 100))
                svc_type = svc.get('service_type', 'internet')
                wan_mode = svc.get('wan_mode', 'bridge')
                wan_ip_mode = svc.get('wan_ip_mode', 'PPPoE')
                vlan_profile = svc.get('vlan_profile', '')
                username = svc.get('pppoe_user', '') or svc.get('username', '')
                password = svc.get('pppoe_pass', '') or svc.get('password', '')
                svc_name = f'service{n}'

                # VLAN mode handling for service definition
                svc_vlan_mode = svc.get('vlan_mode', 'tag')
                svc_cvlan = int(svc.get('cvlan') or 0)
                if svc_vlan_mode == 'untag':
                    vlan_suffix = ''
                elif svc_vlan_mode == 'qinq' and svc_cvlan:
                    vlan_suffix = f' vlan {svc_vlan} cvlan {svc_cvlan}'
                else:
                    vlan_suffix = f' vlan {svc_vlan}'

                # Service definition
                # Nokia style: named services, all on shared gemport 1 + cos.
                if is_nokia:
                    nokia_name = svc.get('name') or f'service{n}'
                    nokia_cos = svc.get('cos', '0') or '0'
                    sc(f'service {nokia_name} gemport 1 cos {nokia_cos}{vlan_suffix}')
                else:
                    needs_iphost = (not use_veip) and (svc_type == 'tr069' or (svc_type == 'internet' and wan_mode in ('nat', 'wan', 'dhcp')))
                    if needs_iphost:
                        sc(f'service {svc_name} gemport {n} iphost {n}{vlan_suffix}')
                    elif not use_veip and n == 1:
                        sc(f'service {svc_name} gemport {n} iphost 1{vlan_suffix}')
                    else:
                        sc(f'service {svc_name} gemport {n}{vlan_suffix}')

                # WAN config
                # For VEIP mode, always use host 1 (VEIP is a single port)
                # For iphost mode, use host {n} (one iphost per service)
                wan_host = '1' if use_veip else str(n)
                if svc_type == 'bridge':
                    pass
                elif svc_type == 'tr069':
                    if not use_veip:
                        sc(f'ip-host {n} dhcp-enable enable ping-response disable traceroute-response disable')
                        sc(f'wan {n} service tr069')
                    elif vlan_profile:
                        sc(f'wan-ip {n} mode dhcp vlan-profile {vlan_profile} host {wan_host}')
                        sc(f'wan-ip {n} ping-response enable traceroute-response enable')
                    has_non_bridge = True
                elif svc_type == 'iptv':
                    pass  # bridge-like
                elif wan_mode == 'nat':
                    if username:
                        sc(f'pppoe {n} nat enable user {username} password {password}')
                        sc(f'wan {n} service internet host {wan_host}')
                        has_non_bridge = True
                elif wan_mode in ('wan', 'dhcp'):
                    # 'dhcp' dari ProvisionWizard = WAN-IP DHCP langsung (wan-ip mode dhcp)
                    if wan_mode == 'dhcp':
                        wan_ip_mode = 'DHCP'
                    if wan_ip_mode == 'PPPoE' and username:
                        if vlan_profile:
                            sc(f'wan-ip {n} mode pppoe username {username} password {password} vlan-profile {vlan_profile} host {wan_host}')
                            sc(f'wan-ip {n} ping-response enable traceroute-response enable')
                            has_non_bridge = True
                        else:
                            # No vlan-profile — fallback to pppoe nat mode (doesn't need vlan-profile)
                            logger.warning(f"[register_unified] No vlan-profile for PPPoE wan-ip, falling back to pppoe nat mode")
                            sc(f'pppoe {n} nat enable user {username} password {password}')
                            sc(f'wan {n} service internet host {wan_host}')
                            has_non_bridge = True
                    elif wan_ip_mode == 'DHCP':
                        if vlan_profile:
                            sc(f'wan-ip {n} mode dhcp vlan-profile {vlan_profile} host {wan_host}')
                            sc(f'wan-ip {n} ping-response enable traceroute-response enable')
                            has_non_bridge = True
                        else:
                            logger.warning(f"[register_unified] No vlan-profile for DHCP wan-ip — skipping wan config")
                    elif wan_ip_mode == 'STATIC':
                        ip_addr = svc.get('ip_address', '')
                        subnet = svc.get('subnet_mask', '')
                        ip_prof = svc.get('ip_profile', '')
                        if ip_prof:
                            sc(f'wan-ip {n} mode static ip-profile {ip_prof} vlan-profile {vlan_profile} host {wan_host}')
                        elif ip_addr:
                            sc(f'wan-ip {n} mode static ip-address {ip_addr} mask {subnet} vlan-profile {vlan_profile} host {wan_host}')
                        sc(f'wan-ip {n} ping-response enable traceroute-response enable')
                        has_non_bridge = True

            # VEIP config (non-ZTE)
            if use_veip:
                sc('vlan port veip_1 mode hybrid')
                sc('vlan port veip_1 vlan 1')

            # Per-port VLAN map: when extra.port_map is non-empty it REPLACES
            # the auto-tag eth block entirely (the map may also cover wifi_0/N
            # and veip_1). Returns the set of ports the map covers so per-SSID
            # wifi tagging below can skip them.
            port_map_ports = self._emit_port_map(sc_warn, extra)
            if not port_map_ports:
                # Auto-tag LAN ports to matching service VLAN
                # eth_0/1 → service 1 VLAN, eth_0/2 → service 2 VLAN, etc.
                # Remaining ports → primary (first) service VLAN
                data_svcs = [s for s in services if s.get('service_type') != 'tr069'] if services else []
                if data_svcs:
                    primary_vlan = int(data_svcs[0].get('vlan', 100))
                    for lp in range(1, 5):  # eth_0/1 through eth_0/4
                        svc_idx = lp - 1
                        port_vlan = int(data_svcs[svc_idx].get('vlan', primary_vlan)) if svc_idx < len(data_svcs) else primary_vlan
                        sc_warn(f'vlan port eth_0/{lp} mode tag vlan {port_vlan}')

            # WiFi VLAN tagging — per-SSID VLAN if provided, else use first service VLAN.
            # Ports already covered by an explicit port_map entry are left alone.
            if pw_ssids:
                wifi_vlan = int((data_svcs or services or [{'vlan': 100}])[0].get('vlan', 100))
                has_per_ssid_vlan = any(s.get('vlan') for s in pw_ssids if s.get('name'))
                if has_per_ssid_vlan:
                    for s in pw_ssids:
                        if s.get('name') and s.get('vlan'):
                            wp = s.get('port', 'wifi_0/1')
                            if wp not in port_map_ports:
                                sc_warn(f'vlan port {wp} mode tag vlan {s["vlan"]}')
                else:
                    for s in pw_ssids:
                        if s.get('name'):
                            wp = s.get('port', 'wifi_0/1')
                            if wp not in port_map_ports:
                                sc_warn(f'vlan port {wp} mode tag vlan {wifi_vlan}')

            # Firewall + security. Nokia ONTs use 'security-mgmt <web-port>'
            # with protocol 'web' only (default port 212); other ONTs get the
            # generic all-protocols line on port 1 when a non-bridge service exists.
            if is_nokia:
                if has_non_bridge:
                    sc('firewall enable level low')
                web_port = extra.get('security_web_port', '') or '212'
                sc(f'security-mgmt {web_port} state enable mode forward protocol web')
            elif has_non_bridge:
                sc('firewall enable level low')
                sc('security-mgmt 1 state enable mode forward protocol web ftp telnet ssh https snmp tr069')

            # TR069 global — index mengikuti index WAN tr069
            if tr069_config and tr069_config.get('enabled'):
                tm_idx = 1
                sc(f'tr069-mgmt {tm_idx} state unlock')
                acs_url = tr069_config.get('acs_url', '') or 'http://192.168.54.254:7547'
                acs_user = tr069_config.get('acs_user', '') or 'acs'
                acs_pass = tr069_config.get('acs_pass', '') or 'acs'
                sc(f'tr069-mgmt {tm_idx} acs {acs_url} validate basic username {acs_user} password {acs_pass}')
                tr069_vlan = tr069_config.get('tr069_vlan', '')
                if not tr069_vlan:
                    _t69 = next((sv for sv in services if sv.get('service_type') == 'tr069'), None)
                    if _t69 and _t69.get('vlan'):
                        tr069_vlan = str(_t69['vlan'])
                    elif _t69 and _t69.get('vlans'):
                        tr069_vlan = str(_t69['vlans'][0])
                tr069_vlan_mode = tr069_config.get('tr069_vlan_mode', 'tag')
                if tr069_vlan and tr069_vlan_mode == 'tag':
                    sc(f'tr069-mgmt {tm_idx} tag pri 0 vlan {tr069_vlan}')
                else:
                    sc(f'tr069-mgmt {tm_idx} untag')

            # WiFi config (ZTE only — separate session after delay for ONU config state "success")
            # OMCI SSID commands require ONU to have processed initial config first
            ssid_needed = any((s.get('name') or '').strip() for s in pw_ssids)
            if ssid_needed:
                self._send_command(tn, 'end')
                logger.info("[register_unified] Waiting 5s for ONU config state to reach 'success' before SSID config...")
                time.sleep(5)
                self._send_command(tn, 'configure terminal')
                self._send_command(tn, f'pon-onu-mng {onu_if}')

                logger.info(f"[register_unified] WiFi SSID config: {len(pw_ssids)} SSIDs to configure")
                for s in pw_ssids:
                    ssid_name = (s.get('name') or '').replace(' ', '_')
                    if not ssid_name:
                        continue
                    wp = s.get('port', 'wifi_0/1')
                    ssid_pass = s.get('pass', '')
                    ssid_auth = s.get('auth', 'wpa2')
                    ssid_enabled = s.get('enabled', True)
                    ssid_hidden = s.get('hidden', False)
                    logger.info(f"[register_unified] WiFi SSID {wp}: name='{ssid_name}' auth='{ssid_auth}' pass={'***' if ssid_pass else '(empty)'} enabled={ssid_enabled} hidden={ssid_hidden}")
                    # Enable/disable WiFi radio interface
                    if ssid_enabled:
                        sc_warn(f'interface wifi {wp} state unlock')
                    else:
                        sc_warn(f'interface wifi {wp} state lock')
                        continue  # No need to config SSID if disabled
                    # Set SSID name + hide/show
                    hide_str = 'enable' if ssid_hidden else 'disable'
                    sc_warn(f'ssid ctrl {wp} name {ssid_name} hide {hide_str}')
                    if ssid_auth != 'open':
                        auth_mode = {'wpa2': 'wpa2-psk', 'wpa': 'wpa-psk', 'mixed': 'wpa-wpa2-psk'}.get(ssid_auth, 'wpa2-psk')
                        # Send auth commands — retry once if first attempt fails (ONU may still be initializing)
                        for attempt in range(2):
                            _, auth_err = self._send_cmd_check(tn, f'ssid auth wpa {wp} {auth_mode}', timeout=10)
                            if auth_err:
                                logger.warning(f"[register_unified] WiFi auth mode attempt {attempt+1} FAILED: 'ssid auth wpa {wp} {auth_mode}' -> {auth_err}")
                                if attempt == 0:
                                    time.sleep(3)
                                    continue
                            else:
                                logger.info(f"[register_unified] WiFi auth mode OK: 'ssid auth wpa {wp} {auth_mode}'")
                            break
                        sc_warn(f'ssid auth wpa {wp} encrypt aes')
                        if ssid_pass:
                            sc_warn(f'ssid auth wpa {wp} key {ssid_pass}')
                    else:
                        # Open auth: set WEP open-system (ZTE's way of truly open auth)
                        # Also clear any previous WPA config to override stale settings
                        sc_warn(f'ssid auth wpa {wp} no-auth')
                        sc_warn(f'ssid auth wpa {wp} encrypt none')
                        sc_warn(f'ssid auth wpa {wp} no-key')
                        sc_warn(f'ssid auth wep {wp} open-system')
                        logger.info(f'[register_unified] Open auth set for {wp}: no-auth, encrypt none, no-key, wep open-system')

            self._send_command(tn, 'end')
            tn.close()
            if last_err:
                # 'onu N ... sn ...' sudah masuk OLT tapi konfigurasi gagal, dan ONU
                # tidak disimpan ke DB → ghost: slot terpakai di OLT, register ulang
                # ditolak. Batalkan registrasi agar OLT kembali bersih.
                if registered_here:
                    return False, f'CLI error: {last_err} — {self._rollback_registration(pon_if, onu_id)}'
                return False, f'CLI error: {last_err}'

            # G7: Read-back verification — confirm ONU is registered
            verify_state = self._verify_onu_registered(frame, slot, port, onu_id, is_epon)
            if verify_state:
                logger.info(f"[register_unified] Read-back OK: ONU {frame}/{slot}/{port}:{onu_id} state={verify_state}")
                return True, f'ONU {frame}/{slot}/{port}:{onu_id} registered (unified, {"VEIP" if use_veip else "iphost"}, state={verify_state})'
            else:
                logger.warning(f"[register_unified] Read-back: ONU {frame}/{slot}/{port}:{onu_id} not found in state table")
                return True, f'ONU {frame}/{slot}/{port}:{onu_id} registered (unified, {"VEIP" if use_veip else "iphost"}) — verification pending (ONU may still be initializing)'
        except Exception as e:
            logger.error(f"register_unified failed: {e}")
            try: tn.close()
            except: pass
            if locals().get('registered_here'):
                return False, f'{e} — {self._rollback_registration(pon_if, onu_id)}'
            return False, str(e)

    def _rollback_registration(self, pon_if, onu_id):
        """Hapus ONU yang baru didaftarkan pada sesi registrasi yang gagal
        ('no onu N') lewat koneksi baru. Mengembalikan keterangan untuk pesan."""
        manual = f'hapus manual: interface {pon_if} → no onu {onu_id}'
        try:
            tn = self._connect()
            if not tn:
                return f'registrasi di OLT TIDAK dapat dibatalkan (koneksi gagal); {manual}'
            try:
                self._send_command(tn, 'end')
                self._send_command(tn, 'configure terminal')
                _, err = self._send_cmd_check(tn, f'interface {pon_if}')
                if not err:
                    _, err = self._send_cmd_check(tn, f'no onu {onu_id}')
                self._send_command(tn, 'end')
            finally:
                try: tn.close()
                except Exception: pass
            if err:
                logger.warning(f"[register] rollback {pon_if} onu {onu_id} gagal: {err}")
                return f'registrasi di OLT gagal dibatalkan ({err}); {manual}'
            logger.info(f"[register] rollback OK: {pon_if} no onu {onu_id}")
            return 'registrasi dibatalkan otomatis di OLT, aman untuk register ulang'
        except Exception as e:
            logger.warning(f"[register] rollback exception: {e}")
            return f'registrasi di OLT TIDAK dapat dibatalkan ({e}); {manual}'

    def collect_vlans(self):
        """Collect VLAN configuration from ZTE C320.
        Sources:
        - 'show vlan summary' for VLAN ID list
        - 'show running-config' for VLAN names, interface VLANs, ONU profiles
        """
        vlans = []
        tn = self._connect()
        if not tn: return vlans
        try:
            # Step 1: Get VLAN IDs from 'show vlan summary'
            output = self._send_command(tn, 'show vlan summary', timeout=20)
            vlan_ids = []
            for line in output.split('\n'):
                line = line.strip()
                if ',' in line or (line and line.replace(' ', '').isdigit()):
                    ids_str = line.replace(' ', '')
                    for part in ids_str.split(','):
                        part = part.strip()
                        if part.isdigit():
                            vlan_ids.append(int(part))
                        elif '-' in part:
                            # Handle ranges like '88-89'
                            try:
                                lo, hi = part.split('-')
                                lo, hi = int(lo), int(hi)
                                vlan_ids.extend(range(lo, hi + 1))
                            except ValueError:
                                continue

            # Step 2: Get VLAN names from running-config 'vlan database' section
            vlan_names = {}
            svi_vlans = set()  # VLANs with L3 interface
            onu_profiles = []  # ONU profile VLAN mappings

            cfg = self._send_command_idle(tn, 'show running-config')
            cfg_lines = cfg.split('\n')
            in_vlan_db = False
            current_vlan = None

            for line in cfg_lines:
                ls = line.strip()

                # Detect vlan database section
                if ls == 'vlan database':
                    in_vlan_db = True
                    continue

                if in_vlan_db:
                    # vlan 1,30,69,88,100,151
                    if ls.startswith('vlan ') and ',' in ls:
                        continue  # bulk declaration, no name
                    # vlan 151
                    elif ls.startswith('vlan ') and ls[5:].isdigit():
                        current_vlan = int(ls[5:])
                    # name VLAN151 (within vlan database context)
                    elif ls.startswith('name ') and current_vlan:
                        vlan_names[current_vlan] = ls.split(' ', 1)[1].strip()
                    # Exit vlan database on blank or other section
                    elif ls and not ls.startswith('name') and not ls.startswith('vlan'):
                        if not ls.startswith('!'):
                            in_vlan_db = False
                            current_vlan = None

                # Detect interface vlan (L3 SVI)
                if ls.startswith('interface vlan '):
                    try:
                        vid = int(ls.split()[-1])
                        svi_vlans.add(vid)
                    except ValueError:
                        pass

                # Detect ONU profile VLAN references
                if ls.startswith('onu profile vlan '):
                    parts = ls.split()
                    if len(parts) >= 8:
                        profile_name = parts[3]
                        cvlan = ''
                        for i, p in enumerate(parts):
                            if p == 'cvlan' and i + 1 < len(parts):
                                cvlan = parts[i + 1]
                        if cvlan:
                            try:
                                onu_profiles.append({
                                    'profile': profile_name,
                                    'vlan_id': int(cvlan)
                                })
                            except ValueError:
                                pass

            # Step 3: Build VLAN list
            for vid in sorted(vlan_ids):
                name = vlan_names.get(vid, f'VLAN-{vid}')
                vlan_type = 'L3 (SVI)' if vid in svi_vlans else 'L2'
                # Find ONU profiles using this VLAN
                profiles_using = [p['profile'] for p in onu_profiles if p['vlan_id'] == vid]
                profiles_str = ', '.join(profiles_using) if profiles_using else ''

                vlans.append({
                    'vlan_id': vid,
                    'name': name,
                    'vlan_name': name,
                    'vlan_type': vlan_type,
                    'onu_profiles': profiles_str,
                })

            tn.write('exit\n'); tn.close()
        except Exception as e:
            logger.error(f"collect_vlans failed: {e}")
            try: tn.close()
            except: pass
        return vlans

    def collect_onu_types(self):
        """Collect supported ONU types from OLT via 'show onu-type'.
        Output is multi-line blocks per type:
          ONU type name:          F660
          PON type:               gpon
          Description:            4GE,2POTS,WIFI
          Max T-CONT:             8
          Max GEM port:           32
          Max switch per slot:    8
          Max IP host:            5
          Max VEIP:               0(default: 1 VEIP)
        """
        onu_types = []
        tn = self._connect()
        if not tn: return onu_types
        try:
            output = self._send_command(tn, 'show onu-type', timeout=30)
            current = {}
            for line in output.split('\n'):
                line = line.strip()
                if not line:
                    if current.get('type_name'):
                        onu_types.append(current)
                        current = {}
                    continue
                if ':' in line:
                    key, _, val = line.partition(':')
                    key = key.strip()
                    val = val.strip()
                    if key == 'ONU type name':
                        if current.get('type_name'):
                            onu_types.append(current)
                        current = {'type_name': val, 'pon_type': '', 'description': '',
                                   'max_tcont': 0, 'max_gem': 0, 'max_switch': 0,
                                   'max_ip_host': 0, 'max_veip': 0}
                    elif key == 'PON type':
                        current['pon_type'] = val
                    elif key == 'Description':
                        current['description'] = val
                    elif key == 'Max T-CONT':
                        try: current['max_tcont'] = int(val)
                        except: current['max_tcont'] = 0
                    elif key == 'Max GEM port':
                        try: current['max_gem'] = int(val)
                        except: current['max_gem'] = 0
                    elif key == 'Max switch per slot':
                        try: current['max_switch'] = int(val)
                        except: current['max_switch'] = 0
                    elif key == 'Max IP host':
                        try: current['max_ip_host'] = int(val)
                        except: current['max_ip_host'] = 0
                    elif key == 'Max VEIP':
                        m = re.search(r'(\d+)', val)
                        current['max_veip'] = int(m.group(1)) if m else 0
            if current.get('type_name'):
                onu_types.append(current)
            tn.write('exit\n'); tn.close()
        except Exception as e:
            logger.error(f"collect_onu_types failed: {e}")
            try: tn.close()
            except: pass
        return onu_types

    def collect_speed_profiles(self):
        """Collect TCONT and traffic profiles from ZTE C320.
        Format: 'Profile name :xxx' then data row(s).
        TCONT: ' 1   10000   0   0   N/A   N/A'
        Traffic: ' 9953280   9953280   default   default'
        """
        profiles = {'tcont': [], 'traffic': []}
        tn = self._connect()
        if not tn: return profiles
        try:
            # --- TCONT profiles ---
            output = self._send_command(tn, 'show gpon profile tcont', timeout=20)
            current_profile = ''
            for line in output.split('\n'):
                stripped = line.strip()
                if not stripped: continue
                # Detect profile name: 'Profile name :default'
                if stripped.lower().startswith('profile name'):
                    parts = stripped.split(':', 1)
                    current_profile = parts[1].strip() if len(parts) > 1 else ''
                    continue
                # Skip header lines
                if any(kw in stripped.upper() for kw in ['TYPE', 'FBW', 'ABW', 'MBW', 'PRIORITY', 'WEIGHT', '---']):
                    continue
                # Parse data row: ' 1   10000   0   0   N/A   N/A'
                parts = stripped.split()
                if len(parts) >= 4 and current_profile:
                    try:
                        type_val = parts[0]
                        fixed = parts[1]
                        assure = parts[2]
                        max_bw = parts[3]
                        profiles['tcont'].append({
                            'name': current_profile, 'type': type_val,
                            'fixed_bandwidth': fixed, 'assured_bandwidth': assure,
                            'max_bandwidth': max_bw
                        })
                    except (ValueError, IndexError):
                        pass

            # --- Traffic profiles ---
            output = self._send_command(tn, 'show gpon profile traffic', timeout=20)
            current_profile = ''
            for line in output.split('\n'):
                stripped = line.strip()
                if not stripped: continue
                # Detect profile name: 'Profile name :default'
                if stripped.lower().startswith('profile name'):
                    parts = stripped.split(':', 1)
                    current_profile = parts[1].strip() if len(parts) > 1 else ''
                    continue
                # Skip header lines
                if any(kw in stripped.upper() for kw in ['SIR', 'PIR', 'CBS', 'PBS', '---']):
                    continue
                # Parse data row: ' 9953280   9953280   default   default'
                parts = stripped.split()
                if len(parts) >= 2 and current_profile:
                    try:
                        sir = parts[0]
                        pir = parts[1]
                        profiles['traffic'].append({
                            'name': current_profile, 'sir': sir, 'pir': pir
                        })
                    except (ValueError, IndexError):
                        pass

            tn.write('exit\n'); tn.close()
        except Exception as e:
            logger.error(f"collect_speed_profiles failed: {e}")
            try: tn.close()
            except: pass
        return profiles

    def collect_wan_ip_profiles(self):
        """Collect WAN IP profiles from OLT.
        Primary: 'show gpon profile wan-ip' (may not be supported on all firmware)
        Fallback: parse 'onu profile vlan <name> tag-mode tag cvlan <N>' from gpon running-config
                  These are the provisioning profiles used by ONUs for WAN IP configuration.
        """
        wan_profiles = []
        tn = self._connect()
        if not tn: return wan_profiles
        try:
            output = self._send_command(tn, 'show gpon profile wan-ip', timeout=20)
            if '%Error' not in output and '%Code' not in output:
                # Primary command worked - parse profile blocks
                current_name = ''
                for line in output.split('\n'):
                    line = line.strip()
                    if not line or '---' in line or line.startswith('Total'): continue
                    if line.lower().startswith('profile name'):
                        parts = line.split(':', 1)
                        current_name = parts[1].strip() if len(parts) > 1 else ''
                        continue
                    if any(kw in line for kw in ['IP Address', 'Netmask', 'Gateway', 'DNS']):
                        continue
                    parts = line.split()
                    if len(parts) >= 1 and current_name:
                        ip_addr = parts[0] if len(parts) > 0 else ''
                        mask = parts[1] if len(parts) > 1 else ''
                        gw = parts[2] if len(parts) > 2 else ''
                        dns1 = parts[3] if len(parts) > 3 else ''
                        dns2 = parts[4] if len(parts) > 4 else ''
                        if '.' in ip_addr or ip_addr == '-':
                            wan_profiles.append({
                                'name': current_name, 'ip_address': ip_addr, 'netmask': mask,
                                'gateway': gw, 'dns1': dns1, 'dns2': dns2
                            })
                            current_name = ''
            else:
                # Fallback: parse 'onu profile vlan <name>' from global running-config
                # show running-config works from EXEC mode — no need to enter configure terminal
                logger.debug('WAN IP profile command not supported, falling back to running-config')
                try:
                    cfg = self._send_command_idle(tn, 'show running-config')
                    # Parse 'onu profile vlan <name> tag-mode tag cvlan <N> [pri <N>]'
                    for line in cfg.split('\n'):
                        ls = line.strip()
                        if ls.startswith('onu profile vlan '):
                            parts = ls.split()
                            # onu profile vlan pppoe tag-mode tag cvlan 30 pri 1
                            if len(parts) >= 7:
                                name = parts[3]  # pppoe
                                cvlan = ''
                                pri = ''
                                for i, p in enumerate(parts):
                                    if p == 'cvlan' and i + 1 < len(parts):
                                        cvlan = parts[i + 1]
                                    if p == 'pri' and i + 1 < len(parts):
                                        pri = parts[i + 1]
                                wan_profiles.append({
                                    'name': name,
                                    'ip_address': 'dhcp',
                                    'netmask': '-',
                                    'gateway': '-',
                                    'dns1': f'cvlan:{cvlan}' if cvlan else '-',
                                    'dns2': f'pri:{pri}' if pri else '-',
                                })
                except Exception as e:
                    logger.warning(f'WAN IP running-config fallback failed: {e}')

            tn.write('exit\n'); tn.close()
        except Exception as e:
            logger.error(f"collect_wan_ip_profiles failed: {e}")
            try: tn.close()
            except: pass
        return wan_profiles

    def collect_uplinks(self):
        """Collect detailed uplink port info from ZTE C320 SMXA / C300 SCXN cards.
        Uses 'show card' to find uplink card slots, then:
        - 'show running-config interface <port>' for config (speed, duplex, VLANs, etc.)
        - 'show interface <port>' for status & statistics (oper status, traffic, counters)
        """
        uplinks = []
        tn = self._connect()
        if not tn: return uplinks
        try:
            # Step 1: Find uplink card slots from 'show card'
            # C320: SMXA  |  C300: SCXN, SCXM, SCXO, HUVQ  |  Also: GICF, GISF
            output = self._send_command(tn, 'show card', timeout=20)
            uplink_slots = []
            for line in output.split('\n'):
                line = line.strip()
                if not line or line.startswith('-') or line.startswith('Rack') or line.startswith('Slot'):
                    continue
                parts = line.split()
                if len(parts) >= 4:
                    try:
                        slot = int(parts[2])
                        cfg_type = parts[3].upper()
                        real_type = parts[4].upper() if len(parts) > 4 and parts[4].isalpha() else ''
                        card_type = real_type if real_type else cfg_type
                        if 'SMXA' in card_type or 'SCXN' in card_type or 'SCXM' in card_type or 'SCXO' in card_type or 'HUVQ' in card_type or 'GICF' in card_type or 'GISF' in card_type:
                            status = parts[-1].upper()
                            port_count = int(parts[5]) if len(parts) > 5 and parts[5].isdigit() else 4
                            uplink_slots.append({'slot': slot, 'ports': port_count, 'status': status})
                    except (ValueError, IndexError):
                        continue

            # Step 1.5: Collect VLAN interface IPs and default gateway
            vlan_ip_map = {}  # vlan_id -> {ip, mask}
            default_gw = ''
            try:
                ip_brief = self._send_command(tn, 'show ip interface brief', timeout=10)
                for line in ip_brief.split('\n'):
                    ls = line.strip()
                    if ls.startswith('vlan') and 'unassigned' not in ls:
                        parts = ls.split()
                        if len(parts) >= 4:
                            vid = parts[0].replace('vlan', '')
                            if vid.isdigit():
                                vlan_ip_map[int(vid)] = {'ip': parts[1], 'mask': parts[2]}
                # Get default gateway from ip route
                route_out = self._send_command(tn, 'show ip route', timeout=10)
                for line in route_out.split('\n'):
                    parts = line.split()
                    if len(parts) >= 4 and parts[0] == '0.0.0.0' and parts[1] == '0.0.0.0':
                        default_gw = parts[2]
                        break
            except Exception as e:
                logger.debug(f"collect_uplinks: ip interface brief failed: {e}")

            # Step 2: For each SMXA slot, get config + stats for each port
            for card in uplink_slots:
                slot = card['slot']
                for port_num in range(1, card['ports'] + 1):
                    for iftype in ['gei', 'xgei']:
                        port_name = f'{iftype}_1/{slot}/{port_num}'

                        # --- Get running-config ---
                        cmd = f'show running-config interface {port_name}'
                        try:
                            cfg_out = self._send_command(tn, cmd, timeout=10)
                            if '%Error' in cfg_out or len(cfg_out.strip()) < 20:
                                continue
                        except Exception:
                            continue

                        info = {
                            'port_name': port_name,
                            'admin_status': 'up',
                            'speed': '',
                            'duplex': 'full',
                            'medium': '',
                            'description': '',
                            'negotiation': 'disable',
                            'flowcontrol': 'disable',
                            'switchport_mode': 'trunk',
                            'vlans_tagged': '',
                            'oper_status': 'down',
                            'line_protocol': 'down',
                            'phy_attribute': '',
                            'linktrap': 'enable',
                            'port_protect': 'disable',
                            'uplink_isolate': 'disable',
                            'port_type': '',
                            'input_rate': '0 Bps',
                            'output_rate': '0 Bps',
                            'input_utilization': '0%',
                            'output_utilization': '0%',
                            'input_packets': 0,
                            'output_packets': 0,
                            'input_bytes': 0,
                            'output_bytes': 0,
                            'crc_errors': 0,
                            'dropped': 0,
                            'ip_vlan_id': 0,
                            'ip_address': '',
                            'ip_mask': '',
                            'ip_gateway': '',
                        }

                        vlan_parts = []
                        for line in cfg_out.split('\n'):
                            ls = line.strip()
                            if ls == 'shutdown':
                                info['admin_status'] = 'down'
                            elif ls == 'no shutdown':
                                info['admin_status'] = 'up'
                            elif ls.startswith('speed '):
                                spd = ls.split()[1] if len(ls.split()) > 1 else ''
                                if spd == '10000': info['speed'] = '10G'
                                elif spd == '1000': info['speed'] = '1G'
                                elif spd == '100': info['speed'] = '100M'
                                else: info['speed'] = spd
                            elif ls.startswith('duplex '):
                                info['duplex'] = ls.split()[1] if len(ls.split()) > 1 else 'full'
                            elif ls.startswith('description '):
                                info['description'] = ls.split(' ', 1)[1] if ' ' in ls else ''
                            elif ls.startswith('hybrid-attribute '):
                                info['medium'] = ls.split()[1] if len(ls.split()) > 1 else ''
                            elif ls.startswith('negotiation '):
                                info['negotiation'] = ls.split()[1] if len(ls.split()) > 1 else 'disable'
                            elif ls.startswith('flowcontrol '):
                                info['flowcontrol'] = ls.split()[1] if len(ls.split()) > 1 else 'disable'
                            elif ls.startswith('switchport mode '):
                                info['switchport_mode'] = ls.split()[2] if len(ls.split()) > 2 else 'trunk'
                            elif ls.startswith('switchport vlan '):
                                v = ls.split('vlan ', 1)[1] if 'vlan ' in ls else ''
                                v = v.replace(' tag', '').strip()
                                if v: vlan_parts.append(v)
                            elif ls.startswith('phy-attribute '):
                                info['phy_attribute'] = ls.split()[1] if len(ls.split()) > 1 else ''
                            elif ls.startswith('linktrap '):
                                info['linktrap'] = ls.split()[1] if len(ls.split()) > 1 else 'enable'
                            elif ls.startswith('port-protect '):
                                info['port_protect'] = ls.split()[1] if len(ls.split()) > 1 else 'disable'
                            elif ls.startswith('uplink-isolate '):
                                info['uplink_isolate'] = ls.split()[1] if len(ls.split()) > 1 else 'disable'

                        info['vlans_tagged'] = ','.join(vlan_parts) if vlan_parts else ''

                        # Match tagged VLANs with VLAN interface IPs
                        for vid_str in vlan_parts:
                            for vid in vid_str.split(','):
                                vid = vid.strip()
                                if vid.isdigit() and int(vid) in vlan_ip_map:
                                    info['ip_vlan_id'] = int(vid)
                                    info['ip_address'] = vlan_ip_map[int(vid)]['ip']
                                    info['ip_mask'] = vlan_ip_map[int(vid)]['mask']
                                    info['ip_gateway'] = default_gw
                                    break

                        # --- Get interface status & stats ---
                        try:
                            intf_out = self._send_command(tn, f'show interface {port_name}', timeout=10)
                            if '%Error' not in intf_out and len(intf_out.strip()) > 20:
                                first_line = intf_out.split('\n')[0].strip() if intf_out.strip() else ''
                                # Parse "xgei_1/3/2 is up, line protocol is up"
                                if 'is up' in first_line.lower():
                                    info['oper_status'] = 'up'
                                else:
                                    info['oper_status'] = 'down'
                                if 'line protocol is up' in first_line.lower():
                                    info['line_protocol'] = 'up'
                                else:
                                    info['line_protocol'] = 'down'
                                # Parse "The port is optical" or "The port is electric"
                                if 'the port is optical' in intf_out.lower():
                                    info['port_type'] = 'optical'
                                elif 'the port is electric' in intf_out.lower():
                                    info['port_type'] = 'electrical'

                                for line in intf_out.split('\n'):
                                    ls = line.strip()
                                    # Parse speed from show interface (e.g. "Speed : 10000" or "Port rate: 10000 Mbps")
                                    if not info['speed']:
                                        m = re.search(r'(?:speed|port rate)\s*[:\s]\s*(\d+)\s*(mbps)?', ls, re.IGNORECASE)
                                        if m:
                                            spd = int(m.group(1))
                                            if spd >= 10000: info['speed'] = '10G'
                                            elif spd >= 1000: info['speed'] = '1G'
                                            elif spd >= 100: info['speed'] = '100M'
                                            else: info['speed'] = str(spd)
                                    # Parse duplex from show interface
                                    if not info['duplex'] or info['duplex'] == 'full':
                                        m = re.search(r'duplex\s*[:\s]\s*(\w+)', ls, re.IGNORECASE)
                                        if m: info['duplex'] = m.group(1).lower()
                                    # Parse medium from show interface
                                    if not info['medium']:
                                        if 'optical' in ls.lower() and 'port' in ls.lower():
                                            info['medium'] = 'fiber'
                                        elif 'electric' in ls.lower() and 'port' in ls.lower():
                                            info['medium'] = 'copper'
                                    # Parse "20 seconds input rate : 9448969 Bps, 7670 pps"
                                    if 'input rate' in ls.lower() and 'seconds' in ls.lower():
                                        m = re.search(r':\s+([\d]+)\s+(Bps|Kbps|Mbps|Gbps)', ls)
                                        if m: info['input_rate'] = f'{m.group(1)} {m.group(2)}'
                                    elif 'output rate' in ls.lower() and 'seconds' in ls.lower():
                                        m = re.search(r':\s+([\d]+)\s+(Bps|Kbps|Mbps|Gbps)', ls)
                                        if m: info['output_rate'] = f'{m.group(1)} {m.group(2)}'
                                    elif 'input' in ls.lower() and 'utilization' in ls.lower():
                                        m = re.search(r'input\s+([\d.]+)%', ls)
                                        if m: info['input_utilization'] = f'{m.group(1)}%'
                                        m2 = re.search(r'output\s+([\d.]+)%', ls)
                                        if m2: info['output_utilization'] = f'{m2.group(1)}%'
                                    elif ls.startswith('Packets') and 'Bytes' in ls:
                                        # Input counters line: Packets : 0  Bytes : 0
                                        p_match = re.search(r'Packets\s*:\s*(\d+)', ls)
                                        b_match = re.search(r'Bytes\s*:\s*(\d+)', ls)
                                        if p_match: info['input_packets'] = int(p_match.group(1))
                                        if b_match: info['input_bytes'] = int(b_match.group(1))
                                    elif 'CRC-ERROR' in ls:
                                        m = re.search(r'CRC-ERROR\s*:\s*(\d+)', ls)
                                        if m: info['crc_errors'] = int(m.group(1))
                                    elif 'Droppeds' in ls or 'Dropped' in ls:
                                        m = re.search(r'Dropped\w*\s*:\s*(\d+)', ls)
                                        if m: info['dropped'] = int(m.group(1))

                        except Exception as e:
                            logger.debug(f'show interface {port_name}: {e}')

                        # --- Get SFP optical module info via Telnet ---
                        # Command: show interface optical-module-info <port_name>
                        # Works for both uplink (xgei/gei) and PON (gpon-olt) ports
                        try:
                            opt_out = self._send_command(tn, f'show interface optical-module-info {port_name}', timeout=10)
                            if '%Error' not in opt_out and '%Invalid' not in opt_out and 'Optical module' in opt_out:
                                def _clean_val(v):
                                    """Remove unit suffixes like (dbm), (km), (v), (mA), (c), (nm)"""
                                    v = re.sub(r'\s*\([^)]*\)\s*$', '', v).strip()
                                    v = re.sub(r'\(dbm\)', '', v, flags=re.IGNORECASE).strip()
                                    v = re.sub(r'\(km\)', '', v, flags=re.IGNORECASE).strip()
                                    v = re.sub(r'\(v\)', '', v, flags=re.IGNORECASE).strip()
                                    v = re.sub(r'\(ma\)', '', v, flags=re.IGNORECASE).strip()
                                    v = re.sub(r'\(c\)', '', v, flags=re.IGNORECASE).strip()
                                    v = re.sub(r'\(nm\)', '', v, flags=re.IGNORECASE).strip()
                                    return v.strip()
                                for line in opt_out.split('\n'):
                                    ls = line.strip()
                                    if not ls or '---' in ls: continue
                                    pairs = re.findall(r'(\S+(?:-\S+)*)\s*:\s*(.+?)(?:\s{2,}|\s*$)', ls)
                                    for key, val in pairs:
                                        key = key.strip().lower()
                                        val = _clean_val(val.strip())
                                        if not val or val == 'N/A': continue
                                        if 'vendor-name' in key: info['sfp_vendor'] = val
                                        elif 'vendor-pn' in key: info['sfp_type'] = val
                                        elif 'vendor-sn' in key: info['sfp_serial'] = val
                                        elif 'module-type' in key and not info.get('sfp_type'): info['sfp_type'] = val
                                        elif 'wavelength' in key: info['sfp_wavelength'] = val
                                        elif 'connector' in key: info['sfp_connector'] = val
                                        elif 'trans-distance' in key: info['sfp_distance'] = val
                                        elif 'rxpower' in key and 'upper' not in key and 'lower' not in key: info['sfp_rx_power'] = val
                                        elif 'txpower' in key and 'upper' not in key and 'lower' not in key: info['sfp_tx_power'] = val
                                        elif 'txbias' in key: info['sfp_bias_current'] = val
                                        elif 'temperature' in key and 'upper' not in key and 'lower' not in key: info['sfp_temperature'] = val
                                        elif 'supply-vol' in key: info['sfp_voltage'] = val
                        except Exception as e:
                            logger.debug(f'optical-module-info {port_name}: {e}')

                        uplinks.append(info)

            tn.write('exit\n'); tn.close()
        except Exception as e:
            logger.error(f"collect_uplinks failed: {e}")
            try: tn.close()
            except: pass
        return uplinks

    def get_ports_traffic_rate(self, port_names):
        """Fetch instantaneous input/output rate (in Mbps) for a list of arbitrary
        port names (uplink gei_x/xgei_x or PON gpon-olt_x) in a single Telnet session.
        Returns dict: {port_name: {'in_mbps': float, 'out_mbps': float}}.
        Works off the '20 seconds input/output rate : X Bps' counters exposed by
        'show interface <port>' on ZTE C320/C300."""
        result = {}
        tn = self._connect()
        if not tn:
            return {pn: {'in_mbps': 0.0, 'out_mbps': 0.0} for pn in port_names}
        try:
            for port_name in port_names:
                in_mbps = out_mbps = 0.0
                try:
                    out = self._send_command(tn, f'show interface {port_name}', timeout=10)
                    if out.strip() and '%Error' not in out:
                        for line in out.split('\n'):
                            ls = line.strip()
                            if 'input rate' in ls.lower():
                                m = re.search(r':\s+([\d.]+)\s+(Bps|Kbps|Mbps|Gbps)', ls, re.IGNORECASE)
                                if m:
                                    in_mbps = _rate_to_mbps(float(m.group(1)), m.group(2))
                            elif 'output rate' in ls.lower():
                                m = re.search(r':\s+([\d.]+)\s+(Bps|Kbps|Mbps|Gbps)', ls, re.IGNORECASE)
                                if m:
                                    out_mbps = _rate_to_mbps(float(m.group(1)), m.group(2))
                except Exception as e:
                    logger.debug(f'get_ports_traffic_rate {port_name}: {e}')
                result[port_name] = {'in_mbps': round(in_mbps, 3), 'out_mbps': round(out_mbps, 3)}
            try:
                tn.write('exit\n')
                tn.close()
            except Exception:
                pass
        except Exception as e:
            logger.error(f'get_ports_traffic_rate failed: {e}')
            try:
                tn.close()
            except Exception:
                pass
        for pn in port_names:
            result.setdefault(pn, {'in_mbps': 0.0, 'out_mbps': 0.0})
        return result

    def get_uplinks_live_traffic(self, port_ids):
        """Fetch live traffic rates for uplink ports in a single Telnet session.
        port_ids: list of (db_id, port_name) tuples
        Returns list of dicts with live rate data for each port.
        """
        result = []
        tn = self._connect()
        if not tn:
            return [{'id': db_id, 'port_name': pn, 'in_rate_str': '0 Bps', 'out_rate_str': '0 Bps',
                     'in_util': '0%', 'out_util': '0%', 'total_in': 0, 'total_out': 0} for db_id, pn in port_ids]
        try:
            for db_id, port_name in port_ids:
                entry = {
                    'id': db_id, 'port_name': port_name,
                    'in_rate_str': '0 Bps', 'out_rate_str': '0 Bps',
                    'in_util': '0%', 'out_util': '0%',
                    'total_in': 0, 'total_out': 0,
                }
                try:
                    out = self._send_command(tn, f'show interface {port_name}', timeout=10)
                    if not out.strip() or '%Error' in out:
                        result.append(entry)
                        continue
                    byte_vals = []  # collect Bytes values in order (input then output)
                    for line in out.split('\n'):
                        ls = line.strip()
                        if 'input rate' in ls.lower() and 'seconds' in ls.lower():
                            m = re.search(r':\s+([\d]+)\s+(Bps|Kbps|Mbps|Gbps)', ls)
                            if m:
                                entry['in_rate_str'] = f'{m.group(1)} {m.group(2)}'
                        elif 'output rate' in ls.lower() and 'seconds' in ls.lower():
                            m = re.search(r':\s+([\d]+)\s+(Bps|Kbps|Mbps|Gbps)', ls)
                            if m:
                                entry['out_rate_str'] = f'{m.group(1)} {m.group(2)}'
                        elif 'utilization' in ls.lower():
                            mi = re.search(r'input\s+([\d.]+)%', ls)
                            if mi:
                                entry['in_util'] = f'{mi.group(1)}%'
                            mo = re.search(r'output\s+([\d.]+)%', ls)
                            if mo:
                                entry['out_util'] = f'{mo.group(1)}%'
                        elif 'Packets' in ls and 'Bytes' in ls:
                            bm = re.search(r'Bytes\s*:\s*(\d+)', ls)
                            if bm:
                                byte_vals.append(int(bm.group(1)))
                    if len(byte_vals) >= 1:
                        entry['total_in'] = byte_vals[0]
                    if len(byte_vals) >= 2:
                        entry['total_out'] = byte_vals[1]
                except Exception:
                    pass
                result.append(entry)
            try:
                tn.write('exit\n')
                tn.close()
            except Exception:
                pass
        except Exception as e:
            logger.error(f'get_uplinks_live_traffic failed: {e}')
            try:
                tn.close()
            except Exception:
                pass
        return result

    def enable_port(self, port_name):
        """Enable a port via CLI: configure terminal > interface <port> > no shutdown"""
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'interface {port_name}\n')
            tn.read_until(b'#', timeout=5)
            tn.write('no shutdown\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            return True, f'Port {port_name} enabled'
        except Exception as e:
            logger.error(f"enable_port {port_name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def disable_port(self, port_name):
        """Disable a port via CLI: configure terminal > interface <port> > shutdown"""
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'interface {port_name}\n')
            tn.read_until(b'#', timeout=5)
            tn.write('shutdown\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            return True, f'Port {port_name} disabled'
        except Exception as e:
            logger.error(f"disable_port {port_name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def set_port_description(self, port_name, description):
        """Set port description via CLI"""
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'interface {port_name}\n')
            tn.read_until(b'#', timeout=5)
            if description:
                tn.write(f'description {description}\n')
            else:
                tn.write('no description\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            return True, f'Port {port_name} description updated'
        except Exception as e:
            logger.error(f"set_port_description {port_name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def configure_port(self, port_name, speed=None, duplex=None, negotiation=None,
                       flowcontrol=None, description=None):
        """Apply multiple port configuration changes in one session.
        CLI syntax (ZTE C320):
          speed 10|100|1000|10000
          duplex full|half
          negotiation auto / no negotiation auto
          flowcontrol enable|disable
          description <text> / no description
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'interface {port_name}\n')
            tn.read_until(b'#', timeout=5)
            cmds = []
            if speed is not None:
                cmds.append(f'speed {speed}')
            if duplex is not None:
                cmds.append(f'duplex {duplex}')
            if negotiation is not None:
                if negotiation == 'auto':
                    cmds.append('negotiation auto')
                else:
                    cmds.append('no negotiation auto')
            if flowcontrol is not None:
                cmds.append(f'flowcontrol {flowcontrol}')
            if description is not None:
                if description:
                    cmds.append(f'description {description}')
                else:
                    cmds.append('no description')

            for cmd in cmds:
                tn.write(cmd + '\n')
                tn.read_until(b'#', timeout=5)

            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.close()
            return True, f'Port {port_name} configured: {", ".join(cmds)}'
        except Exception as e:
            logger.error(f"configure_port {port_name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def set_uplink_ip(self, port_name, vlan_id, ip_address, ip_mask, gateway=None):
        """Set or remove IP address on a VLAN interface (SVI) tagged on an uplink port.
        CLI syntax (ZTE C320/C300):
          interface vlan <id>
            ip address <ip> <mask>   /   no ip address
          interface <port>
            switchport vlan <id> tag
          ip route 0.0.0.0 0.0.0.0 <gateway>
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)

            if ip_address and ip_mask and vlan_id:
                # Create/configure VLAN interface
                tn.write(f'interface vlan {vlan_id}\n')
                resp = tn.read_until(b'#', timeout=5)
                if b'Error' in resp or b'Invalid' in resp:
                    tn.close()
                    return False, f'Failed to create vlan{vlan_id} interface'
                tn.write(f'ip address {ip_address} {ip_mask}\n')
                tn.read_until(b'#', timeout=5)
                tn.write('exit\n')
                tn.read_until(b'#', timeout=5)

                # Make sure VLAN is tagged on the uplink port
                tn.write(f'interface {port_name}\n')
                tn.read_until(b'#', timeout=5)
                tn.write(f'switchport vlan {vlan_id} tag\n')
                tn.read_until(b'#', timeout=5)
                tn.write('exit\n')
                tn.read_until(b'#', timeout=5)

                # Set default gateway
                if gateway:
                    tn.write(f'ip route 0.0.0.0 0.0.0.0 {gateway}\n')
                    tn.read_until(b'#', timeout=5)
            else:
                # Remove IP from VLAN interface
                if vlan_id:
                    tn.write(f'interface vlan {vlan_id}\n')
                    resp = tn.read_until(b'#', timeout=5)
                    if b'Error' not in resp:
                        tn.write('no ip address\n')
                        tn.read_until(b'#', timeout=5)
                        tn.write('exit\n')
                        tn.read_until(b'#', timeout=5)

            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.close()
            if ip_address:
                return True, f'IP {ip_address}/{ip_mask} set on vlan{vlan_id}, tagged to {port_name}'
            else:
                return True, f'IP removed from vlan{vlan_id}'
        except Exception as e:
            logger.error(f"set_uplink_ip {port_name} vlan{vlan_id} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def _is_cli_error(self, out):
        """True when the CLI output carries a real error.
        %Code 60550 ('Port already in the vlan') is benign — the desired state
        is already present. %Info (e.g. 20272 after 'configure terminal') is
        informational, not an error."""
        if not out:
            return False
        if '%Error' in out:
            return True
        if '%Code' in out and '60550' not in out:
            return True
        return False

    def _cli_cmd(self, tn, cmd, timeout=10):
        """Send one CLI command via _send_command; raise RuntimeError carrying
        the OLT's error line when the output contains %Error/%Code."""
        out = self._send_command(tn, cmd, timeout=timeout)
        logger.debug(f"[cli] {cmd} -> {out.strip()[:300]}")
        if self._is_cli_error(out):
            err_line = next(
                (l.strip() for l in out.split('\n') if '%Error' in l or '%Code' in l),
                out.strip() or cmd)
            raise RuntimeError(err_line)
        return out

    def _read_port_vlans(self, tn, port_name):
        """Read a port's tagged VLAN set + switchport mode via
        `show running-config interface <port>` — works from enable mode and is
        small/fast, unlike bare `show running-config` (120 KB, desyncs the
        prompt read). Returns (mode_str_or_'', set_of_vlan_strs); ('', set())
        when the command is rejected."""
        out = self._send_command(tn, f'show running-config interface {port_name}', timeout=10)
        logger.debug(f"[cli] show running-config interface {port_name} -> {out.strip()[:500]}")
        if '%Error' in out:
            return '', set()
        mode = ''
        vlans = set()
        for line in out.split('\n'):
            line = line.strip()
            if line.startswith('switchport mode '):
                mode = line.split()[-1].strip()
            elif line.startswith('switchport vlan ') and line.endswith('tag'):
                v_part = line[len('switchport vlan '):-len(' tag')]
                for v in v_part.split(','):
                    v = v.strip()
                    if v.isdigit():
                        vlans.add(v)
        return mode, vlans

    def set_vlan_trunk(self, port_name, vlan_ids, mode='trunk'):
        """Set the port's tagged VLAN set to exactly `vlan_ids` using a diff —
        only adds/removes what changed (never remove-all-then-add), checks
        every command for OLT errors, and verifies by re-reading the port
        config afterwards. Stashes the verified result on
        self.last_port_vlans / self.last_port_mode for the caller to persist."""
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            # Read current state BEFORE entering config mode
            current_mode, current = self._read_port_vlans(tn, port_name)
            try:
                desired = {str(int(v)) for v in vlan_ids}
            except ValueError:
                tn.close()
                return False, f'VLAN ID tidak valid: {vlan_ids}'

            self._cli_cmd(tn, 'configure terminal', timeout=5)
            self._cli_cmd(tn, f'interface {port_name}', timeout=5)
            if mode and mode != current_mode:
                self._cli_cmd(tn, f'switchport mode {mode}', timeout=5)
            to_remove = current - desired
            to_add = desired - current
            if to_remove:
                self._cli_cmd(tn, f'no switchport vlan {",".join(sorted(to_remove, key=int))}', timeout=10)
            if to_add:
                self._cli_cmd(tn, f'switchport vlan {",".join(sorted(to_add, key=int))} tag', timeout=10)
            self._send_command(tn, 'exit', timeout=5)
            self._send_command(tn, 'exit', timeout=5)

            # Verify against what the OLT actually has now
            actual_mode, actual = self._read_port_vlans(tn, port_name)
            tn.close()
            self.last_port_vlans = sorted(actual, key=int)
            self.last_port_mode = actual_mode
            ok = (desired <= actual) if desired else (not actual)
            if ok:
                return True, f'Port {port_name}: VLAN tag = {",".join(sorted(actual, key=int)) or "none"}'
            logger.warning(f"set_vlan_trunk {port_name} verify failed: wanted {sorted(desired, key=int)}, got {sorted(actual, key=int)}")
            return False, (f'Verifikasi gagal — VLAN di OLT sekarang: '
                           f'{",".join(sorted(actual, key=int)) or "none"}, '
                           f'diminta: {",".join(sorted(desired, key=int)) or "none"}')
        except RuntimeError as e:
            logger.warning(f"set_vlan_trunk {port_name} rejected by OLT: {e}")
            try:
                self._send_command(tn, 'exit', timeout=5)
                self._send_command(tn, 'exit', timeout=5)
            except Exception:
                pass
            try: tn.close()
            except: pass
            return False, f'OLT menolak perintah: {e}'
        except Exception as e:
            logger.error(f"set_vlan_trunk {port_name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def remove_vlan_from_port(self, port_name, vlan_ids):
        """Remove specific VLAN IDs from a port — only issues `no switchport
        vlan` for VLANs actually present, checks for errors, verifies by
        re-reading. Stashes the result on self.last_port_vlans."""
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            _, current = self._read_port_vlans(tn, port_name)
            try:
                remove = {str(int(v)) for v in vlan_ids}
            except ValueError:
                tn.close()
                return False, f'VLAN ID tidak valid: {vlan_ids}'

            self._cli_cmd(tn, 'configure terminal', timeout=5)
            self._cli_cmd(tn, f'interface {port_name}', timeout=5)
            to_remove = remove & current
            if to_remove:
                self._cli_cmd(tn, f'no switchport vlan {",".join(sorted(to_remove, key=int))}', timeout=10)
            self._send_command(tn, 'exit', timeout=5)
            self._send_command(tn, 'exit', timeout=5)

            actual_mode, actual = self._read_port_vlans(tn, port_name)
            tn.close()
            self.last_port_vlans = sorted(actual, key=int)
            self.last_port_mode = actual_mode
            still = remove & actual
            if still:
                logger.warning(f"remove_vlan_from_port {port_name} verify failed: {sorted(still, key=int)} still tagged")
                return False, (f'Verifikasi gagal — VLAN masih ter-tag di {port_name}: '
                               f'{",".join(sorted(still, key=int))}')
            return True, f'Port {port_name}: VLAN tag = {",".join(sorted(actual, key=int)) or "none"}'
        except RuntimeError as e:
            logger.warning(f"remove_vlan_from_port {port_name} rejected by OLT: {e}")
            try:
                self._send_command(tn, 'exit', timeout=5)
                self._send_command(tn, 'exit', timeout=5)
            except Exception:
                pass
            try: tn.close()
            except: pass
            return False, f'OLT menolak perintah: {e}'
        except Exception as e:
            logger.error(f"remove_vlan_from_port {port_name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def create_vlan(self, vlan_id, vlan_name=''):
        """Create a VLAN.
        CLI: configure terminal > vlan database > vlan <id> [name <name>]
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write('vlan database\n')
            resp = tn.read_until(b'#', timeout=5)
            cmd = f'vlan {vlan_id}'
            if vlan_name:
                cmd += f' name {vlan_name}'
            tn.write(cmd + '\n')
            resp = tn.read_until(b'#', timeout=5)
            resp_str = resp.decode('utf-8', errors='replace')
            logger.info(f"[create_vlan] vlan {vlan_id} response: {resp_str.strip()}")
            if 'Error' in resp_str or 'Invalid' in resp_str or 'incomplete' in resp_str.lower():
                tn.write('exit\n')
                tn.read_until(b'#', timeout=3)
                tn.write('exit\n'); tn.close()
                return False, f'OLT rejected VLAN {vlan_id}: {resp_str.strip()}'
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            return True, f'VLAN {vlan_id} created'
        except Exception as e:
            logger.error(f"create_vlan {vlan_id} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def rename_vlan(self, vlan_id, new_name):
        """Rename a VLAN.
        CLI: configure terminal > vlan database > vlan <id> name <name>
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write('vlan database\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'vlan {vlan_id} name {new_name}\n')
            resp = tn.read_until(b'#', timeout=5)
            resp_str = resp.decode('utf-8', errors='replace')
            logger.info(f"[rename_vlan] vlan {vlan_id} response: {resp_str.strip()}")
            if 'Error' in resp_str or 'Invalid' in resp_str:
                tn.write('exit\n')
                tn.read_until(b'#', timeout=3)
                tn.write('exit\n'); tn.close()
                return False, f'OLT rejected rename: {resp_str.strip()}'
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            return True, f'VLAN {vlan_id} renamed to {new_name}'
        except Exception as e:
            logger.error(f"rename_vlan {vlan_id} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def delete_vlan(self, vlan_id):
        """Delete a VLAN.
        CLI: configure terminal > vlan database > no vlan <id>
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write('vlan database\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'no vlan {vlan_id}\n')
            resp = tn.read_until(b'#', timeout=10)
            resp_str = resp.decode('utf-8', errors='replace')
            logger.info(f"[delete_vlan] vlan {vlan_id} response: {resp_str.strip()}")
            if 'Error' in resp_str or 'Invalid' in resp_str:
                tn.write('exit\n')
                tn.read_until(b'#', timeout=3)
                tn.write('exit\n'); tn.close()
                return False, f'OLT rejected delete: {resp_str.strip()}'
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            return True, f'VLAN {vlan_id} deleted'
        except Exception as e:
            logger.error(f"delete_vlan {vlan_id} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def add_onu_type(self, type_name, pon_type='gpon', description='', max_tcont=8, max_gem=32,
                     max_switch=8, max_flow=32, max_ip_host=5, interfaces=None):
        """Add a new ONU type with full CLI commands.
        CLI sequence:
          configure terminal > pon
          onu-type <name> gpon description <desc>
          onu-type <name> gpon max-tcont <N>
          onu-type <name> gpon max-gemport <N>
          onu-type <name> gpon max-switch-perslot <N>
          onu-type <name> gpon max-flow-perswitch <N>
          onu-type <name> gpon max-iphost <N>
          onu-type-if <name> eth_0/1
          onu-type-if <name> wifi_0/1
          ...
          exit > exit > exit
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write('pon\n')
            tn.read_until(b'#', timeout=5)
            # 1. Create type with description
            cmd = f'onu-type {type_name} {pon_type}'
            if description:
                cmd += f' description {description}'
            tn.write(cmd + '\n')
            out = tn.read_until(b'#', timeout=5).decode('utf-8', errors='replace')
            if 'Error' in out or 'error' in out:
                tn.write('exit\n'); tn.read_until(b'#', timeout=5)
                tn.write('exit\n'); tn.read_until(b'#', timeout=5)
                tn.write('exit\n'); tn.close()
                return False, f'CLI error: {out.strip()[:200]}'
            # 2. Set max-tcont
            if max_tcont:
                tn.write(f'onu-type {type_name} {pon_type} max-tcont {max_tcont}\n')
                tn.read_until(b'#', timeout=5)
            # 3. Set max-gemport
            if max_gem:
                tn.write(f'onu-type {type_name} {pon_type} max-gemport {max_gem}\n')
                tn.read_until(b'#', timeout=5)
            # 4. Set max-switch-perslot
            if max_switch:
                tn.write(f'onu-type {type_name} {pon_type} max-switch-perslot {max_switch}\n')
                tn.read_until(b'#', timeout=5)
            # 5. Set max-flow-perswitch
            if max_flow:
                tn.write(f'onu-type {type_name} {pon_type} max-flow-perswitch {max_flow}\n')
                tn.read_until(b'#', timeout=5)
            # 6. Set max-iphost
            if max_ip_host:
                tn.write(f'onu-type {type_name} {pon_type} max-iphost {max_ip_host}\n')
                tn.read_until(b'#', timeout=5)
            # 7. Add interfaces (onu-type-if)
            if interfaces:
                for iface in interfaces:
                    iface = iface.strip()
                    if iface:
                        tn.write(f'onu-type-if {type_name} {iface}\n')
                        tn.read_until(b'#', timeout=5)
            # Exit: pon > configure > enable
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            return True, f'ONU type {type_name} added'
        except Exception as e:
            logger.error(f"add_onu_type {type_name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def delete_onu_type(self, type_name):
        """Delete an ONU type.
        CLI: configure terminal > pon > no onu-type <name>
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write('pon\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'no onu-type {type_name}\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            return True, f'ONU type {type_name} deleted'
        except Exception as e:
            logger.error(f"delete_onu_type {type_name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def create_tcont_profile(self, name, tcont_type='1', max_bw='0'):
        """Create a TCONT profile.
        CLI: configure terminal > gpon > profile tcont <name> type <N> maximum <bw>
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write('gpon\n')
            tn.read_until(b'#', timeout=5)
            cmd = f'profile tcont {name} type {tcont_type}'
            if max_bw and max_bw != '0':
                cmd += f' maximum {max_bw}'
            tn.write(cmd + '\n')
            out = tn.read_until(b'#', timeout=5).decode('utf-8', errors='replace')
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            if 'Successful' in out:
                return True, f'TCONT profile {name} created'
            return False, f'CLI error: {out.strip()[:100]}'
        except Exception as e:
            logger.error(f"create_tcont_profile {name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def delete_tcont_profile(self, name):
        """Delete a TCONT profile.
        CLI: configure terminal > gpon > no profile tcont <name>
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write('gpon\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'no profile tcont {name}\n')
            out = tn.read_until(b'#', timeout=5).decode('utf-8', errors='replace')
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            if 'Successful' in out or 'ok' in out.lower():
                return True, f'TCONT profile {name} deleted'
            return False, f'CLI error: {out.strip()[:100]}'
        except Exception as e:
            logger.error(f"delete_tcont_profile {name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def create_traffic_profile(self, name, sir='0', pir='0'):
        """Create a Traffic profile.
        CLI: configure terminal > gpon > profile traffic <name> sir <sir> pir <pir>
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write('gpon\n')
            tn.read_until(b'#', timeout=5)
            cmd = f'profile traffic {name} sir {sir} pir {pir}'
            tn.write(cmd + '\n')
            out = tn.read_until(b'#', timeout=5).decode('utf-8', errors='replace')
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            if 'Successful' in out:
                return True, f'Traffic profile {name} created'
            return False, f'CLI error: {out.strip()[:100]}'
        except Exception as e:
            logger.error(f"create_traffic_profile {name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def delete_traffic_profile(self, name):
        """Delete a Traffic profile.
        CLI: configure terminal > gpon > no profile traffic <name>
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write('gpon\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'no profile traffic {name}\n')
            out = tn.read_until(b'#', timeout=5).decode('utf-8', errors='replace')
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            if 'Successful' in out or 'ok' in out.lower():
                return True, f'Traffic profile {name} deleted'
            return False, f'CLI error: {out.strip()[:100]}'
        except Exception as e:
            logger.error(f"delete_traffic_profile {name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def create_wan_ip_profile(self, name, ip_address='', netmask='', gateway='', dns1='', dns2=''):
        """Create a WAN IP profile.
        CLI: configure terminal > gpon > profile wan-ip <name> ipaddress <ip> netmask <mask> gateway <gw>
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write('gpon\n')
            tn.read_until(b'#', timeout=5)
            cmd = f'profile wan-ip {name} ipaddress {ip_address} netmask {netmask} gateway {gateway}'
            if dns1:
                cmd += f' primary-dns {dns1}'
            if dns2:
                cmd += f' secondary-dns {dns2}'
            tn.write(cmd + '\n')
            out = tn.read_until(b'#', timeout=5).decode('utf-8', errors='replace')
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            if 'Successful' in out or '[ok]' in out.lower():
                return True, f'WAN IP profile {name} created'
            return False, f'CLI error: {out.strip()[:100]}'
        except Exception as e:
            logger.error(f"create_wan_ip_profile {name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def delete_wan_ip_profile(self, name):
        """Delete a WAN IP profile.
        CLI: configure terminal > gpon > no profile wan-ip <name>
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write('gpon\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'no profile wan-ip {name}\n')
            out = tn.read_until(b'#', timeout=5).decode('utf-8', errors='replace')
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            if 'Successful' in out or 'ok' in out.lower():
                return True, f'WAN IP profile {name} deleted'
            return False, f'CLI error: {out.strip()[:100]}'
        except Exception as e:
            logger.error(f"delete_wan_ip_profile {name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def collect_pon_port_stats(self, slot):
        """Collect per-port PON port info including ONU stats and config.
        Uses:
        - 'show gpon onu state gpon-olt_1/<slot>/<port>' for ONU counts (GPON)
        - 'show epon onu state epon-olt_1/<slot>/<port>' for ONU counts (EPON)
        - 'show running-config interface gpon-olt_1/<slot>/<port>' for port config
        Returns list of dicts."""
        ports = []
        tn = self._connect()
        if not tn: return ports
        try:
            output = self._send_command(tn, 'show card', timeout=10)
            port_count = 16  # default
            is_epon_card = False
            for line in output.split('\n'):
                line = line.strip()
                parts = line.split()
                if len(parts) >= 6:
                    try:
                        s = int(parts[2])
                        if s == slot:
                            pc = parts[5]
                            if pc.isdigit():
                                port_count = int(pc)
                            cfg_type = parts[3].upper() if len(parts) > 3 else ''
                            if cfg_type.startswith('ETG'):
                                is_epon_card = True
                    except (ValueError, IndexError):
                        continue

            prefix = 'epon-olt' if is_epon_card else 'gpon-olt'
            onu_cmd = 'show epon onu state' if is_epon_card else 'show gpon onu state'

            for port_num in range(1, port_count + 1):
                port_info = {
                    'port_number': port_num,
                    'port_name': f'{prefix}_1/{slot}/{port_num}',
                    'admin_status': 'up',
                    'name': '',
                    'description': '',
                    'linktrap': 'disable',
                    'onu_count': 0,
                    'onu_online': 0,
                    'onu_offline': 0,
                }
                try:
                    # Get ONU state counts
                    cmd = f'{onu_cmd} {prefix}_1/{slot}/{port_num}'
                    out = self._send_command(tn, cmd, timeout=10)
                    total = online = offline = dyinggasp = 0
                    for line in out.split('\n'):
                        line = line.strip()
                        if not line or '---' in line or line.startswith('OnuIndex'): continue
                        # Skip summary line like "ONU Number: 39/40"
                        if line.startswith('ONU'): continue
                        parts = line.split()
                        if len(parts) < 4 or '/' not in parts[0] or ':' not in parts[0]: continue
                        import re as _re
                        if is_epon_card:
                            # EPON format: epon-onu_1/2/2:1  online  ...  MAC
                            if not _re.match(r'^epon-onu_\d+/\d+/\d+:\d+$', parts[0]): continue
                            total += 1
                            status_word = parts[1].lower() if len(parts) > 1 else ''
                            if 'online' in status_word:
                                online += 1
                            elif 'dying' in status_word:
                                dyinggasp += 1
                                offline += 1
                            else:
                                offline += 1
                        else:
                            # GPON format: 1/1/1:1  ...  ready
                            if not _re.match(r'^\d+/\d+/\d+:\d+$', parts[0]): continue
                            total += 1
                            phase = parts[3].lower() if len(parts) > 3 else ''
                            if 'working' in phase:
                                online += 1
                            elif 'dyinggasp' in phase:
                                dyinggasp += 1
                                offline += 1
                            else:
                                offline += 1
                    port_info['onu_count'] = total
                    port_info['onu_online'] = online
                    port_info['onu_offline'] = offline
                except Exception as e:
                    logger.debug(f'pon state {slot}/{port_num}: {e}')

                try:
                    # Get port config
                    cmd = f'show running-config interface {prefix}_1/{slot}/{port_num}'
                    out = self._send_command(tn, cmd, timeout=10)
                    if '%Error' not in out and len(out.strip()) > 20:
                        for line in out.split('\n'):
                            ls = line.strip()
                            if ls == 'shutdown':
                                port_info['admin_status'] = 'down'
                            elif ls == 'no shutdown':
                                port_info['admin_status'] = 'up'
                            elif ls.startswith('name ') and not ls.startswith('name onu'):
                                port_info['name'] = ls.split(' ', 1)[1] if ' ' in ls else ''
                            elif ls.startswith('description '):
                                port_info['description'] = ls.split(' ', 1)[1] if ' ' in ls else ''
                            elif ls.startswith('linktrap enable'):
                                port_info['linktrap'] = 'enable'
                            elif ls.startswith('linktrap disable'):
                                port_info['linktrap'] = 'disable'
                except Exception as e:
                    logger.debug(f'pon config {slot}/{port_num}: {e}')

                # Get optical module info for this PON port
                try:
                    pon_name = f'{prefix}_1/{slot}/{port_num}'
                    opt_out = self._send_command(tn, f'show interface optical-module-info {pon_name}', timeout=10)
                    if '%Error' not in opt_out and 'Optical module' in opt_out:
                        def _clean_pon_val(v):
                            v = re.sub(r'\s*\([^)]*\)\s*$', '', v).strip()
                            v = re.sub(r'\(dbm\)', '', v, flags=re.IGNORECASE).strip()
                            v = re.sub(r'\(km\)', '', v, flags=re.IGNORECASE).strip()
                            v = re.sub(r'\(v\)', '', v, flags=re.IGNORECASE).strip()
                            v = re.sub(r'\(ma\)', '', v, flags=re.IGNORECASE).strip()
                            v = re.sub(r'\(c\)', '', v, flags=re.IGNORECASE).strip()
                            v = re.sub(r'\(nm\)', '', v, flags=re.IGNORECASE).strip()
                            return v.strip()
                        for line in opt_out.split('\n'):
                            ls = line.strip()
                            if not ls: continue
                            pairs = re.findall(r'(\S+(?:-\S+)*)\s*:\s*(.+?)(?:\s{2,}|\s*$)', ls)
                            for key, val in pairs:
                                key = key.strip().lower()
                                val = _clean_pon_val(val.strip())
                                if not val or val == 'N/A': continue
                                if 'vendor-name' in key: port_info['sfp_vendor'] = val
                                elif 'vendor-pn' in key: port_info['sfp_type'] = val
                                elif 'vendor-sn' in key: port_info['sfp_serial'] = val
                                elif 'wavelength' in key: port_info['sfp_wavelength'] = val
                                elif 'connector' in key: port_info['sfp_connector'] = val
                                elif 'trans-distance' in key: port_info['sfp_distance'] = val
                                elif 'txpower' in key and 'upper' not in key and 'lower' not in key: port_info['sfp_tx_power'] = val
                                elif 'temperature' in key and 'upper' not in key and 'lower' not in key: port_info['sfp_temperature'] = val
                                elif 'supply-vol' in key: port_info['sfp_voltage'] = val
                                elif 'txbias' in key: port_info['sfp_bias_current'] = val
                                elif 'rxpower' in key and 'upper' not in key and 'lower' not in key: port_info['sfp_rx_power'] = val
                except Exception as e:
                    logger.debug(f'pon optical-module-info {slot}/{port_num}: {e}')

                ports.append(port_info)

            tn.write('exit\n'); tn.close()
        except Exception as e:
            logger.error(f"collect_pon_port_stats slot {slot} failed: {e}")
            try: tn.close()
            except: pass
        return ports

    def toggle_pon_port(self, port_name, enable=True):
        """Enable or disable a PON port.
        CLI: configure terminal > interface gpon-olt_1/1/1 > no shutdown | shutdown
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'interface {port_name}\n')
            tn.read_until(b'#', timeout=5)
            tn.write(('no shutdown' if enable else 'shutdown') + '\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            return True, f'PON port {port_name} {"enabled" if enable else "disabled"}'
        except Exception as e:
            logger.error(f"toggle_pon_port {port_name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def set_pon_port_name(self, port_name, new_name):
        """Set PON port alias name.
        CLI: configure terminal > interface gpon-olt_1/1/1 > name <text>
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'interface {port_name}\n')
            tn.read_until(b'#', timeout=5)
            if new_name:
                tn.write(f'name {new_name}\n')
            else:
                tn.write('no name\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            return True, f'PON port {port_name} name updated'
        except Exception as e:
            logger.error(f"set_pon_port_name {port_name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def set_pon_port_description(self, port_name, description):
        """Set PON port description.
        CLI: configure terminal > interface gpon-olt_1/1/1 > description <text>
        """
        tn = self._connect()
        if not tn: return False, 'Telnet connection failed'
        try:
            tn.write('configure terminal\n')
            tn.read_until(b'#', timeout=5)
            tn.write(f'interface {port_name}\n')
            tn.read_until(b'#', timeout=5)
            if description:
                tn.write(f'description {description}\n')
            else:
                tn.write('no description\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n')
            tn.read_until(b'#', timeout=5)
            tn.write('exit\n'); tn.close()
            return True, f'PON port {port_name} description updated'
        except Exception as e:
            logger.error(f"set_pon_port_description {port_name} failed: {e}")
            try: tn.close()
            except: pass
            return False, str(e)

    def collect_onu_detail(self, frame, slot, port, onu_id, is_epon=False):
        """Collect ALL ONU data using ZTE C320 Telnet commands.

        Key discovery: ZTE C320 stores ONU config in TWO sections of 'show running-config':
          1. interface gpon-onu_X/Y/Z:N — tcont, gemport, service-port, name, description
          2. pon-onu-mng gpon-onu_X/Y/Z:N — service-to-vlan mapping, VEIP mode,
             eth_0/N vlan mode, wifi_0/N vlan mode, tr069-mgmt

        R-Config reads BOTH sections. We must do the same.
        For EPON ONUs, only running-config is available (no detail-info/equip).
        """
        result = {}
        tn = self._connect()
        if not tn: return result
        try:
            prefix = 'epon-onu' if is_epon else 'gpon-onu'
            olt_prefix = 'epon-olt' if is_epon else 'gpon-olt'
            iface = f'{prefix}_{frame}/{slot}/{port}:{onu_id}'
            olt_iface = f'{olt_prefix}_{frame}/{slot}/{port}'

            if is_epon:
                # EPON: running-config for name/desc/service-ports + power attenuation for optical + interface for traffic
                cfg = self._send_command(tn, f'show running-config interface {iface}', timeout=12)
                result['raw_config'] = cfg.strip()
                result['running_config_raw'] = cfg.strip()
                result['services'] = []
                result['wan_services'] = {'service1': {}, 'service2': {}, 'service3': {}, 'service4': {}}
                result['tcont_profiles'] = []
                result['gemports'] = []
                result['wifi_entries'] = []
                result['eth_entries'] = []
                result['veip_entries'] = []
                result['tr069_entries'] = []
                result['remote_access'] = []
                # Get ONU type from PON port running-config
                try:
                    olt_cfg = self._send_command(tn, f'show running-config interface {olt_iface}', timeout=8)
                    if olt_cfg and '%Error' not in olt_cfg:
                        for line in olt_cfg.split('\n'):
                            ls = line.strip()
                            tm = re.match(r'onu\s+(\d+)\s+type\s+(\S+)\s+mac\s+(\S+)', ls)
                            if tm and int(tm.group(1)) == onu_id:
                                result['onu_type'] = tm.group(2)
                                break
                except Exception:
                    pass
                wan_svc_idx = 0
                for line in cfg.split('\n'):
                    ls = line.strip()
                    if ls.startswith('property description'):
                        desc_raw = ls.split('description', 1)[1].strip() if 'description' in ls else ''
                        if desc_raw:
                            parts = desc_raw.split('$$')
                            parts = [p.strip() for p in parts if p.strip()]
                            if len(parts) >= 2:
                                result['name'] = parts[0]
                                result['description'] = parts[1]
                            elif len(parts) == 1:
                                result['name'] = parts[0]
                    elif ls.startswith('name ') and not result.get('name'):
                        result['name'] = ls.split(' ', 1)[1].strip() if ' ' in ls else ''
                    elif ls.startswith('description ') and not result.get('description'):
                        result['description'] = ls.split(' ', 1)[1].strip() if ' ' in ls else ''
                    elif ls.startswith('service-port '):
                        result['services'].append(ls)
                        parts = ls.split()
                        svc = {}
                        for i, p in enumerate(parts):
                            if p == 'vport' and i+1 < len(parts): svc['vport'] = parts[i+1]
                            elif p == 'user-vlan' and i+1 < len(parts): svc['user_vlan'] = parts[i+1]
                            elif p == 'vlan' and i+1 < len(parts) and (i == 0 or parts[i-1] != 'user-vlan'):
                                svc['vlan'] = parts[i+1]
                        if wan_svc_idx < 4:
                            result['wan_services'][f'service{wan_svc_idx+1}'] = svc
                            wan_svc_idx += 1
                # Power attenuation — same command works for EPON
                try:
                    opt_out = self._send_command(tn, f'show pon power attenuation {iface}', timeout=10)
                    if opt_out and 'Error' not in opt_out and 'Incomplete' not in opt_out:
                        for line in opt_out.split('\n'):
                            ls = line.strip()
                            ll = ls.lower()
                            if ll.startswith('up'):
                                rx_m = re.search(r'Rx\s*:\s*([-]?\d+\.?\d*)', ls)
                                tx_m = re.search(r'Tx\s*:\s*([-]?\d+\.?\d*)', ls)
                                if rx_m:
                                    result['rx_power'] = float(rx_m.group(1))
                                if tx_m:
                                    result['tx_power'] = float(tx_m.group(1))
                            elif ll.startswith('down'):
                                rx_m = re.search(r'Rx\s*:\s*([-]?\d+\.?\d*)', ls)
                                if rx_m:
                                    result['onu_rx_power'] = float(rx_m.group(1))
                except Exception:
                    pass
                # Traffic stats from 'show interface'
                try:
                    intf_out = self._send_command(tn, f'show interface {iface}', timeout=10)
                    if intf_out and 'Error' not in intf_out:
                        in_input = False
                        in_output = False
                        for line in intf_out.split('\n'):
                            ls = line.strip()
                            ll = ls.lower()
                            if ll == 'input:':
                                in_input = True; in_output = False
                            elif ll == 'output:':
                                in_input = False; in_output = True
                            elif ls.startswith('Bytes') and ':' in ls:
                                val_str = ls.split(':', 1)[1].strip().split()[0]
                                try:
                                    val = int(val_str)
                                    if in_input:
                                        result['input_bytes'] = val
                                    elif in_output:
                                        result['output_bytes'] = val
                                except ValueError:
                                    pass
                            elif 'input rate' in ll and ':' in ls:
                                rate_m = re.search(r'(\d+)\s*Bps', ls)
                                if rate_m:
                                    result['input_rate_bps'] = int(rate_m.group(1))
                            elif 'output rate' in ll and ':' in ls:
                                rate_m = re.search(r'(\d+)\s*Bps', ls)
                                if rate_m:
                                    result['output_rate_bps'] = int(rate_m.group(1))
                except Exception:
                    pass
                # ONU state from 'show epon onu state'
                try:
                    state_out = self._send_command(tn, f'show epon onu state', timeout=15)
                    for line in state_out.split('\n'):
                        line = line.strip()
                        m = re.match(r'epon-onu_\d+/\d+/\d+:\d+\s+(\S+)', line)
                        if m and str(onu_id) in line:
                            status = m.group(1).lower()
                            if 'online' in status:
                                result['state'] = 'ready'
                            elif 'power' in status or 'off' in status:
                                result['state'] = 'offline'
                            elif 'los' in status:
                                result['state'] = 'los'
                            elif 'dying' in status:
                                result['state'] = 'dyinggasp'
                            else:
                                result['state'] = status
                            break
                except Exception:
                    pass
                tn.write('exit\n'); tn.close()
                return result

            # ── 1. detail-info: name, status, distance, power, history ──
            output = self._send_command(tn, f'show gpon onu detail-info {iface}', timeout=15)
            in_history = False
            for line in output.split('\n'):
                ls = line.strip()
                if '------' in ls:
                    in_history = True
                    continue
                if in_history:
                    hm = re.match(r'\s*\d+\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s*(.*)', ls)
                    if hm:
                        offline_time = hm.group(2).strip()
                        cause = hm.group(3).strip() or 'Online'
                        # Match R-Config: show all entries including 0000-00-00
                        if '0000-00-00' in offline_time:
                            # ONU is currently online — show with cause as "-"
                            result.setdefault('history_raw', []).append({'timestamp': hm.group(1).strip(), 'status': '-'})
                        else:
                            result.setdefault('history_raw', []).append({'timestamp': offline_time, 'status': cause})
                    continue
                if ':' in ls:
                    key = ls.split(':', 1)[0].strip()
                    val = ls.split(':', 1)[1].strip()
                    if key == 'Name': result['name'] = val
                    elif key == 'Type': result['onu_type'] = val
                    elif key == 'State': result['state'] = val
                    elif key == 'Admin state': result['admin_state'] = val
                    elif key == 'Phase state': result['phase_state'] = val
                    elif key == 'Config state': result['config_state'] = val
                    elif key == 'Authentication mode': result['auth_mode'] = val
                    elif key == 'Serial number': result['serial'] = val
                    elif key == 'Description': result['description'] = val
                    elif key == 'ONU Distance':
                        dm = re.search(r'(\d+)', val)
                        result['distance_m'] = int(dm.group(1)) if dm else 0
                    elif key == 'Online Duration': result['online_duration'] = val
                    elif key in ('RX Power', 'Rx Power'):
                        pm = re.search(r'[-]?[\d.]+', val)
                        if pm: result['rx_power'] = float(pm.group())
                    elif key in ('TX Power', 'Tx Power'):
                        pm = re.search(r'[-]?[\d.]+', val)
                        if pm: result['tx_power'] = float(pm.group())
                    elif key == 'FEC': result['fec'] = val
                    elif key == 'DBA Mode': result['dba_mode'] = val

            # ── 2. remote-onu equip: model, actual_type ──
            equip = self._send_command(tn, f'show gpon remote-onu equip {iface}', timeout=10)
            if 'Error' not in equip and 'Invalid' not in equip:
                for line in equip.split('\n'):
                    ls = line.strip()
                    if ':' in ls:
                        k = ls.split(':', 1)[0].strip()
                        v = ls.split(':', 1)[1].strip()
                        if k == 'Equipment ID': result['actual_type'] = v
                        elif k == 'Vendor ID': result['vendor_id'] = v
                        elif k == 'Model': result['model'] = v

            # ── 2b. Get RX/TX power via Telnet (show pon power attenuation) ──
            # This is the most accurate source, matching R-Config Get Status.
            # ZTE C320 V2.1.0 detail-info does NOT report RX/TX Power fields.
            # Run if either rx_power (OLT RX) or onu_rx_power (ONU RX) is missing.
            if 'rx_power' not in result or 'onu_rx_power' not in result:
                try:
                    opt_out = self._send_command(tn, f'show pon power attenuation {iface}', timeout=10)
                    if opt_out and 'Error' not in opt_out and 'Incomplete' not in opt_out:
                        for line in opt_out.split('\n'):
                            ls = line.strip()
                            ll = ls.lower()
                            if ll.startswith('up'):
                                rx_m = re.search(r'Rx\s*:\s*([-]?\d+\.?\d*)', ls)
                                tx_m = re.search(r'Tx\s*:\s*([-]?\d+\.?\d*)', ls)
                                if rx_m:
                                    result['rx_power'] = float(rx_m.group(1))      # OLT RX (upstream)
                                if tx_m:
                                    result['tx_power'] = float(tx_m.group(1))       # ONU TX (upstream)
                            elif ll.startswith('down'):
                                rx_m = re.search(r'Rx\s*:\s*([-]?\d+\.?\d*)', ls)
                                tx_m = re.search(r'Tx\s*:\s*([-]?\d+\.?\d*)', ls)
                                if rx_m:
                                    result['onu_rx_power'] = float(rx_m.group(1))   # ONU RX (downstream)
                                if tx_m:
                                    pass  # OLT TX not stored in DB
                except Exception:
                    pass

            # ── 2c. SNMP fallback if Telnet power attenuation didn't work ──
            if 'rx_power' not in result or 'onu_rx_power' not in result:
                try:
                    import asyncio as _aio
                    from pysnmp.hlapi.v1arch.asyncio import Slim as _Slim, ObjectType as _OT, ObjectIdentity as _OI
                    BOARD1_BASE = 268500992
                    PON_INCREMENT = 256
                    pon_index = BOARD1_BASE + port * PON_INCREMENT
                    oid_onu_rx = f'1.3.6.1.4.1.3902.1012.3.50.12.1.1.10.{pon_index}.{onu_id}.1'
                    oid_tx = f'1.3.6.1.4.1.3902.1012.3.50.12.1.1.11.{pon_index}.{onu_id}.1'
                    oid_olt_rx = f'1.3.6.1.4.1.3902.1012.3.50.12.1.1.18.{pon_index}.{onu_id}.1'
                    async def _get_signal():
                        slim = _Slim(1)
                        try:
                            ei, es, eidx, vb = await slim.get(
                                'public', self.ip, 161,
                                _OT(_OI(oid_onu_rx)),
                                _OT(_OI(oid_tx)),
                                _OT(_OI(oid_olt_rx)),
                                timeout=5, retries=2)
                            if not ei and not es:
                                return (int(vb[0][1]), int(vb[1][1]), int(vb[2][1]))
                        finally:
                            slim.close()
                        return None
                    loop = _aio.new_event_loop()
                    try:
                        sig = loop.run_until_complete(_get_signal())
                        if sig:
                            olt_rx_val = decode_rx_power(sig[2])  # OLT RX (OID .18) — WRONG on V2.1.0, fallback only
                            onu_rx_val = decode_rx_power(sig[0])  # ONU RX (OID .10) — correct
                            tx_val = decode_rx_power(sig[1])      # TX (OID .11)
                            # Only fill rx_power from SNMP if Telnet didn't provide it.
                            # OID .18 value will be inaccurate but better than None for offline ONUs.
                            if 'rx_power' not in result and olt_rx_val is not None:
                                result['rx_power'] = olt_rx_val
                            if 'onu_rx_power' not in result and onu_rx_val is not None:
                                result['onu_rx_power'] = onu_rx_val
                            if 'tx_power' not in result and tx_val is not None:
                                result['tx_power'] = tx_val
                    finally:
                        loop.close()
                except Exception:
                    pass  # SNMP fallback failed, keep rx_power absent

            # ── 3. running-config: use per-interface command (fast) + fallback ──
            # 'show running-config interface {iface}' works on all firmware
            cfg_interface = self._send_command(tn, f'show running-config interface {iface}', timeout=15)
            # De-wrap immediately, before any parsing/display use below — a long
            # tcont/gemport/service-port line (e.g. a lengthy profile name) can
            # hit the OLT's ~80-char wrap column exactly like the pon-onu-mng
            # case (see _join_wrapped_lines), silently corrupting whatever
            # keyword it cuts through.
            cfg_interface = self._join_wrapped_lines(cfg_interface)

            # 'show running-config pon-onu-mng {iface}' does NOT work on V2.1.0
            # Try it first (fast on newer firmware), fall back to full running-config
            cfg_ponmng = self._send_command(tn, f'show running-config pon-onu-mng {iface}', timeout=15)
            if '%Error' in cfg_ponmng or 'Invalid' in cfg_ponmng:
                # Fallback: full running-config, extract only pon-onu-mng section
                global_cfg = self._send_command_idle(tn, 'show running-config')
                cfg_ponmng = ''
                in_section = False
                for line in global_cfg.split('\n'):
                    ls = line.strip()
                    if ls == f'pon-onu-mng {iface}':
                        in_section = True
                        cfg_ponmng += line + '\n'
                        continue
                    elif in_section and (ls.startswith('pon-onu-mng ') or ls == '!' or ls == 'end'):
                        if ls == '!':
                            cfg_ponmng += line + '\n'
                        in_section = False
                        continue
                    if in_section:
                        cfg_ponmng += line + '\n'

            result['running_config_raw'] = cfg_interface.strip()
            result['ponmng_config_raw'] = cfg_ponmng.strip()

            # ── 4. Parse interface section: tcont, gemport, service-port ──
            result['services'] = []
            result['tcont_profiles'] = []
            result['gemports'] = []
            result['wan_services'] = {'service1': {}, 'service2': {}, 'service3': {}, 'service4': {}}
            wan_svc_idx = 0

            for line in cfg_interface.split('\n'):
                ls = line.strip()
                if not ls or ls.startswith('!') or ls.startswith('end') or ls.startswith('interface'):
                    continue
                if ls.startswith('service-port '):
                    result['services'].append(ls)
                    parts = ls.split()
                    svc = {}
                    for i, p in enumerate(parts):
                        if p == 'vport' and i+1 < len(parts): svc['vport'] = parts[i+1]
                        elif p == 'user-vlan' and i+1 < len(parts): svc['user_vlan'] = parts[i+1]
                        elif p == 'vlan' and i+1 < len(parts): svc['vlan'] = parts[i+1]
                        elif p == 'gemport' and i+1 < len(parts): svc['gemport'] = parts[i+1]
                    if wan_svc_idx < 4:
                        result['wan_services'][f'service{wan_svc_idx+1}'] = svc
                        wan_svc_idx += 1
                elif ls.startswith('tcont '):
                    result['tcont_profiles'].append(ls)
                elif ls.startswith('gemport '):
                    result['gemports'].append(ls)

            # ── 5. Parse pon-onu-mng section ──
            # This is the GOLDEN source for VEIP mode, WiFi, Ethernet, TR069, WAN mode
            result['veip_entries'] = []
            result['tr069_entries'] = []
            result['wifi_entries'] = []
            result['eth_entries'] = []
            result['remote_access'] = []
            # Keyed by service/host number — an ONU can have several `wan-ip N ...`
            # or `pppoe N ...` lines (one per WAN service); a single shared variable
            # here would get clobbered by the last line parsed, silently losing the
            # mode/host/profile for every service but the last one.
            wan_ip_modes = {}  # svc_num -> {mode, vlan_profile, host}
            pppoe_modes = {}   # host_id -> {nat, username, password}
            has_veip_vlan = False  # Track if veip has vlan port config
            eth_by_port = {}  # Dedup: keep last entry per port number
            eth_locked_ports = set()  # Track locked ports (processed after vlan lines)

            # Fix line wrapping: join continuation lines (non-indented lines that aren't section headers)
            cfg_ponmng_fixed = self._join_wrapped_lines(cfg_ponmng)

            for line in cfg_ponmng_fixed.split('\n'):
                ls = line.strip()
                if not ls or ls.startswith('!') or ls.startswith('pon-onu-mng'):
                    continue

                # vlan port veip_1 mode hybrid
                if ls.startswith('vlan port veip'):
                    m = re.match(r'vlan port veip_(\d+)\s+mode\s+(\S+)', ls)
                    if m:
                        has_veip_vlan = True
                        result['veip_entries'].append({
                            'veip_id': m.group(1),
                            'status': 'UP',
                            'mode': m.group(2).capitalize(),
                            'vlan': '',
                            'priority': '0',
                            'iana': 'N/A'
                        })

                # vlan port eth_0/1 mode tag vlan 30
                elif ls.startswith('vlan port eth_'):
                    m = re.match(r'vlan port eth_0/(\d+)\s+mode\s+(\S+)(?:\s+vlan\s+(\S+))?', ls)
                    if m:
                        port_num = m.group(1)
                        mode = m.group(2)
                        vlan = m.group(3) or ''
                        # Keep only the LAST entry per port (dedup duplicate lines)
                        eth_by_port[port_num] = {
                            'gemport': port_num,
                            'status': 'up',
                            'mode': 'Access' if mode == 'tag' else mode.capitalize(),
                            'access_vlan': vlan or '--',
                            'dhcp_mode': 'Auto',
                            'changes': '0'
                        }

                # interface eth eth_0/2 state lock  (detect locked/disabled ports)
                elif ls.startswith('interface eth eth_0/') and 'state lock' in ls:
                    m = re.match(r'interface eth eth_0/(\d+)\s+state\s+lock', ls)
                    if m:
                        eth_locked_ports.add(m.group(1))

                # ssid ctrl wifi_0/1 name MySSID — actual SSID name set via OMCI
                elif ls.startswith('ssid ctrl wifi_'):
                    m = re.match(r'ssid ctrl wifi_0/(\d+)\s+name\s+(.+)', ls)
                    if m:
                        wifi_num = m.group(1)
                        ssid_name = m.group(2).strip()
                        # Update existing entry or create new one
                        existing = next((w for w in result['wifi_entries'] if w.get('wifi_num') == wifi_num), None)
                        if existing:
                            existing['ssid_name'] = ssid_name
                        else:
                            result['wifi_entries'].append({
                                'wifi_num': wifi_num,
                                'ssid_name': ssid_name,
                                'status': 'up',
                                'mode': 'DHCP From Onu',
                                'vlan': '',
                                'priority': '0'
                            })

                # vlan port wifi_0/1 mode tag vlan 30
                elif ls.startswith('vlan port wifi_'):
                    m = re.match(r'vlan port wifi_0/(\d+)\s+mode\s+(\S+)(?:\s+vlan\s+(\S+))?', ls)
                    if m:
                        wifi_num = m.group(1)
                        mode = m.group(2)
                        vlan = m.group(3) or ''
                        wifi_mode = 'Access' if mode in ('tag', 'tagged') else 'DHCP From Onu'
                        # Update existing entry (from ssid ctrl) or create new
                        existing = next((w for w in result['wifi_entries'] if w.get('wifi_num') == wifi_num), None)
                        if existing:
                            existing['mode'] = wifi_mode
                            if vlan:
                                existing['vlan'] = vlan
                        else:
                            result['wifi_entries'].append({
                                'wifi_num': wifi_num,
                                'ssid_name': f'Wifi {wifi_num}',
                                'status': 'up',
                                'mode': wifi_mode,
                                'vlan': vlan or '',
                                'priority': '0'
                            })

                # vlan port wifi_0/1 priority 5
                elif ls.startswith('vlan port wifi_') and 'priority' in ls:
                    m = re.match(r'vlan port wifi_0/(\d+)\s+priority\s+(\d+)', ls)
                    if m:
                        wifi_num = m.group(1)
                        pri = m.group(2)
                        existing = next((w for w in result['wifi_entries'] if w.get('wifi_num') == wifi_num), None)
                        if existing:
                            existing['priority'] = pri

                # ssid auth wpa wifi_0/1 encrypt aes key fatimah1 — ZTE typical format (WPA2-PSK implied)
                # ssid auth wpa wifi_0/1 wpa2-psk — explicit auth type (some firmware versions)
                # ssid auth wpa wifi_0/1 encrypt aes — encryption only (no key = no password set)
                # ssid auth wpa wifi_0/1 key MyPassword — password on separate line
                # ssid auth wpa wifi_0/1 no-auth — open auth (no password)
                # ssid auth wep wifi_0/2 open-system — WEP open-system (also open auth)
                elif ls.startswith('ssid auth ') and 'wifi_' in ls:
                    m = re.match(r'ssid auth (\w+) wifi_0/(\d+)\s+(.*)', ls)
                    if m:
                        auth_proto = m.group(1)  # 'wpa' or 'wep'
                        wifi_num = m.group(2)
                        rest = m.group(3).strip()
                        existing = next((w for w in result['wifi_entries'] if w.get('wifi_num') == wifi_num), None)
                        if existing:
                            first_word = rest.split()[0] if rest.split() else ''
                            # Auth type detection — normalize to canonical values
                            if first_word in ('wpa2-psk', 'wpa-psk', 'wpa-wpa2-psk'):
                                existing['ssid_auth_type'] = first_word
                            elif first_word in ('no-auth', 'open', 'open-system'):
                                existing['ssid_auth_type'] = 'open'
                            elif first_word in ('encrypt', 'key') or not first_word:
                                # ZTE typical: 'ssid auth wpa wifi_0/N encrypt aes key PASS'
                                # No explicit auth mode → WPA with AES = WPA2-PSK
                                if auth_proto == 'wpa':
                                    existing['ssid_auth_type'] = existing.get('ssid_auth_type', 'wpa2-psk')
                                elif auth_proto == 'wep':
                                    existing['ssid_auth_type'] = 'open'
                            # Password: "encrypt aes key MyPassword" (combined) or "key MyPassword" (separate)
                            km = re.match(r'encrypt\s+\S+\s+key\s+(.+)', rest)
                            if km:
                                existing['ssid_password'] = km.group(1).strip()
                            else:
                                km2 = re.match(r'key\s+(.+)', rest)
                                if km2:
                                    existing['ssid_password'] = km2.group(1).strip()

                # tr069-mgmt 1 state unlock
                elif ls.startswith('tr069-mgmt') and 'state' in ls and 'acs' not in ls:
                    m = re.match(r'tr069-mgmt\s+(\d+)\s+state\s+(\S+)', ls)
                    if m:
                        result.setdefault('_tr069_state', {})[m.group(1)] = m.group(2)

                # tr069-mgmt 1 acs http://... validate basic username acs password acs
                elif ls.startswith('tr069-mgmt') and 'acs' in ls:
                    m = re.match(r'tr069-mgmt\s+(\d+)\s+acs\s+(\S+)\s+validate\s+\S+\s+username\s+(\S+)\s+password\s+(.+)', ls)
                    if m:
                        tid = m.group(1)
                        state = result.get('_tr069_state', {}).get(tid, 'unlock')
                        result['tr069_entries'].append({
                            'veip_id': tid,
                            'acs_url': m.group(2),
                            'username': m.group(3),
                            'password': m.group(4).strip(),
                            'vlan': 'untag',
                            'admin_status': state
                        })

                # service VLAN0030 gemport 1 iphost 1 vlan 30
                elif ls.startswith('service ') and 'gemport' in ls:
                    m = re.match(r'service\s+(\S+)\s+gemport\s+(\d+)', ls)
                    if m:
                        result.setdefault('ponmng_services', []).append({
                            'service_number': m.group(1),
                            'gem_port': m.group(2),
                        })

                # wan-ip 1 mode dhcp vlan-profile genieacs host 1
                # wan-ip 1 mode pppoe vlan-profile pppoe host 1
                elif ls.startswith('wan-ip '):
                    m = re.match(r'wan-ip\s+(\d+)\s+mode\s+(\S+)', ls)
                    if m:
                        svc_num = m.group(1)
                        mode = m.group(2)
                        entry = {'svc_num': svc_num, 'mode': mode}
                        vp = re.search(r'vlan-profile\s+(\S+)', ls)
                        if vp: entry['vlan_profile'] = vp.group(1)
                        host = re.search(r'host\s+(\S+)', ls)
                        if host: entry['host'] = host.group(1)
                        wan_ip_modes[svc_num] = entry

                # pppoe 1 nat enable user server2 password salfanet
                elif ls.startswith('pppoe '):
                    m = re.match(r'pppoe\s+(\d+)\s+nat\s+(\S+)\s+user\s+(\S+)\s+password\s+(\S+)', ls)
                    if m:
                        pppoe_modes[m.group(1)] = {
                            'host_id': m.group(1),
                            'nat': m.group(2),
                            'username': m.group(3),
                            'password': m.group(4),
                        }

            # ── 6. Use remote-onu commands as primary/enrichment data ──
            # VEIP: remote-onu veip is primary source for status + IANA
            veip_out = self._send_command(tn, f'show gpon remote-onu veip {iface}', timeout=10)
            if veip_out.strip() and 'Error' not in veip_out and 'Invalid' not in veip_out and 'No relate' not in veip_out:
                veip_admin = 'unlock'
                veip_iana = 'N/A'
                for line in veip_out.split('\n'):
                    ls = line.strip()
                    if ':' in ls:
                        k = ls.split(':', 1)[0].strip()
                        v = ls.split(':', 1)[1].strip()
                        if k == 'Admin status': veip_admin = v
                        elif k == 'IANA assigned port' and v and v.lower() != 'none': veip_iana = v
                if not result['veip_entries']:
                    # No vlan port veip in pon-onu-mng → mode = N/A (R-Config shows N/A)
                    result['veip_entries'].append({
                        'veip_id': '1', 'status': 'UP' if veip_admin == 'unlock' else 'DOWN',
                        'mode': 'N/A', 'vlan': '', 'priority': '0', 'iana': veip_iana
                    })
                else:
                    result['veip_entries'][0]['status'] = 'UP' if veip_admin == 'unlock' else 'DOWN'
                    result['veip_entries'][0]['iana'] = veip_iana

            # TR069: always use remote-onu as primary source (even if disabled/lock)
            tr069_out = self._send_command(tn, f'show gpon remote-onu tr069 {iface}', timeout=10)
            if tr069_out.strip() and 'Error' not in tr069_out and 'Invalid' not in tr069_out:
                t9 = {}
                for line in tr069_out.split('\n'):
                    ls = line.strip()
                    if ':' in ls:
                        k = ls.split(':', 1)[0].strip()
                        v = ls.split(':', 1)[1].strip()
                        if k == 'Admin status': t9['admin_status'] = v
                        elif k == 'ACS': t9['acs_url'] = v
                        elif k == 'Username': t9['username'] = v
                        elif k == 'Password': t9['password'] = v
                        elif k == 'Tag':
                            # Format: "priority : 0, vlan : 1010" or "untag"
                            if 'vlan' in v.lower() and 'priority' in v.lower():
                                # Parse "priority : 0, vlan : 1010"
                                import re as _re
                                vlan_m = _re.search(r'vlan\s*:\s*(\d+)', v, _re.IGNORECASE)
                                pri_m = _re.search(r'priority\s*:\s*(\d+)', v, _re.IGNORECASE)
                                t9['vlan'] = vlan_m.group(1) if vlan_m else 'untag'
                                t9['priority'] = pri_m.group(1) if pri_m else '0'
                            else:
                                t9['vlan'] = 'untag'
                                t9['priority'] = '0'
                if result['tr069_entries']:
                    result['tr069_entries'][0]['admin_status'] = t9.get('admin_status', 'unlock')
                    result['tr069_entries'][0]['vlan'] = t9.get('vlan', 'untag')
                    result['tr069_entries'][0]['priority'] = t9.get('priority', '0')
                    if t9.get('acs_url'):
                        result['tr069_entries'][0]['acs_url'] = t9['acs_url']
                    if t9.get('username'):
                        result['tr069_entries'][0]['username'] = t9['username']
                    if t9.get('password'):
                        result['tr069_entries'][0]['password'] = t9['password']
                else:
                    result['tr069_entries'].append({
                        'veip_id': '1',
                        'acs_url': t9.get('acs_url', '') or '',
                        'username': t9.get('username', '') or '',
                        'password': t9.get('password', '') or '',
                        'vlan': t9.get('vlan', 'untag') or 'untag',
                        'priority': t9.get('priority', '0') or '0',
                        'admin_status': t9.get('admin_status', 'unlock') or 'unlock'
                    })

            # ── 8. Build WAN service details ──
            # Parse tcont profiles from interface section
            tcont_map = {}  # tcont_id -> profile_name
            tcont_name_map = {}  # tcont_id -> service_name
            gem_tcont = {}  # gem_id -> tcont_id
            gem_downstream = {}  # gem_id -> downstream_profile

            for l in cfg_interface.split('\n'):
                ls = l.strip()
                # tcont 1 name VLAN0030 profile UP-PPPOE
                m = re.match(r'tcont\s+(\d+)\s+name\s+(\S+)\s+profile\s+(\S+)', ls)
                if m:
                    tcont_name_map[m.group(1)] = m.group(2)
                    tcont_map[m.group(1)] = m.group(3)
                    continue
                # tcont 1 profile UP-PPPOE (no name)
                m = re.match(r'tcont\s+(\d+)\s+profile\s+(\S+)', ls)
                if m:
                    tcont_map[m.group(1)] = m.group(2)
                    continue
                # gemport 1 tcont 1  OR  gemport 1 name <name> tcont 1
                m = re.match(r'gemport\s+(\d+)(?:\s+name\s+\S+)?\s+tcont\s+(\d+)', ls)
                if m:
                    gem_tcont[m.group(1)] = m.group(2)
                    continue
                # gemport 1 traffic-limit downstream DOWN-PPPOE
                m = re.match(r'gemport\s+(\d+)\s+traffic-limit\s+downstream\s+(\S+)', ls)
                if m:
                    gem_downstream[m.group(1)] = m.group(2)
                    continue

            # Parse service names from pon-onu-mng
            # Build ordered list of (service_name, gem_id, vlan) from pon-onu-mng
            ponmng_services_ordered = []
            for l in cfg_ponmng.split('\n'):
                ls = l.strip()
                # service ACS gemport 1 cos 0 vlan 100
                # service 200 gemport 1 cos 0 vlan 200
                m = re.match(r'service\s+(\S+)\s+gemport\s+(\d+)(?:\s+.*?vlan\s+(\d+))?', ls)
                if m:
                    ponmng_services_ordered.append({
                        'name': m.group(1),
                        'gem_id': m.group(2),
                        'vlan': m.group(3) or '',
                    })

            # Build final WAN services
            for svc_idx in range(1, 5):
                svc_key = f'service{svc_idx}'
                svc = result['wan_services'].get(svc_key, {})
                if svc:
                    # service-port uses 'vport' which maps 1:1 to gemport in ZTE GPON
                    gem_id = svc.get('gemport') or svc.get('vport') or str(svc_idx)
                    tcont_id = gem_tcont.get(gem_id)

                    # Upload profile = tcont profile name (UP-PPPOE)
                    svc['upload_profile'] = tcont_map.get(tcont_id, '-')

                    # Download profile = traffic-limit downstream if exists, else 'default'
                    svc['download_profile'] = gem_downstream.get(gem_id, 'default')

                    # Service name from pon-onu-mng — match by order (service-port idx ↔ ponmng service idx)
                    if svc_idx <= len(ponmng_services_ordered):
                        pms = ponmng_services_ordered[svc_idx - 1]
                        svc['service_name'] = pms['name']
                        # Also fill VLAN from pon-onu-mng if not already set
                        if not svc.get('vlan') and pms['vlan']:
                            svc['vlan'] = pms['vlan']
                    else:
                        svc['service_name'] = f'service{svc_idx}'

                    # Determine mode from wan-ip or pppoe config in pon-onu-mng —
                    # look up this service's own entry, not whichever wan-ip/pppoe
                    # line happened to be parsed last (see wan_ip_modes/pppoe_modes
                    # above: an ONU with several WAN services has several of these
                    # lines, one per service).
                    svc_wan_ip_mode = wan_ip_modes.get(str(svc_idx))
                    svc_pppoe_mode = pppoe_modes.get(str(svc_idx))
                    if svc_wan_ip_mode:
                        # wan-ip 1 mode dhcp → "Wan-IP - DHCP"
                        # wan-ip 1 mode pppoe → "Wan-IP - PPPOE"
                        ip_mode = svc_wan_ip_mode.get('mode', 'dhcp').upper()
                        svc['mode'] = f'Wan-IP - {ip_mode}'
                        svc['wan_ip_profile'] = svc_wan_ip_mode.get('vlan_profile', '')
                        svc['wan_ip_host'] = svc_wan_ip_mode.get('host', '')
                    elif svc_pppoe_mode:
                        # pppoe 1 nat enable user X password Y → "PPPoE NAT" (only for matching service)
                        nat = svc_pppoe_mode.get('nat', 'enable')
                        svc['mode'] = 'PPPoE NAT' if nat == 'enable' else 'PPPoE'
                        svc['pppoe_username'] = svc_pppoe_mode.get('username', '')
                        svc['pppoe_password'] = svc_pppoe_mode.get('password', '')
                        svc['pppoe_nat'] = nat
                        svc['pppoe_host'] = svc_pppoe_mode.get('host_id', '1')
                    else:
                        svc['mode'] = 'Bridge / ONU Webpage'

            # ── 8b. Fetch actual WAN IP via show gpon onu iphost ──
            # ── 8b. Fetch actual WAN IP via show gpon remote-onu ip-host ──
            iphost_out = self._send_command(tn, f'show gpon remote-onu ip-host {iface}', timeout=15)
            if iphost_out.strip() and 'Error' not in iphost_out and 'Invalid' not in iphost_out and 'No relate' not in iphost_out:
                # Parse multi-block format:
                # Host ID:            1
                # Current IP address: 172.16.8.2
                # ... (repeats for each host)
                host_ips = {}  # host_id -> current_ip
                current_host_id = None
                for line in iphost_out.split('\n'):
                    ls = line.strip()
                    if ':' in ls:
                        k = ls.split(':', 1)[0].strip()
                        v = ls.split(':', 1)[1].strip()
                        if k == 'Host ID':
                            current_host_id = v
                        elif k == 'Current IP address' and current_host_id:
                            if v and v != '0.0.0.0' and '.' in v:
                                host_ips[current_host_id] = v
                if not host_ips:
                    # ip-host responded but none of its lines matched the expected
                    # "Host ID:"/"Current IP address:" labels — some third-party ONT
                    # firmwares (seen with some Huawei units) phrase this OMCI dump
                    # slightly differently. Logged so a mismatch can be diagnosed
                    # from server logs without needing a live SSH session.
                    logger.warning(f"[live-detail] {iface}: ip-host returned data but no Host ID/Current IP address lines matched — raw: {iphost_out[:500]!r}")
                # Assign IP to matching WAN services
                for host_id, host_ip in host_ips.items():
                    # Try exact match via wan_ip_host
                    assigned = False
                    for svc_idx2 in range(1, 5):
                        svc_key2 = f'service{svc_idx2}'
                        svc2 = result['wan_services'].get(svc_key2, {})
                        if svc2 and str(svc2.get('wan_ip_host', '')) == str(host_id):
                            svc2['ip'] = host_ip
                            assigned = True
                            break
                    if not assigned and len(host_ips) == 1:
                        # Only one host reported at all — unambiguous, so assign it
                        # to the first Wan-IP service without an IP yet, regardless
                        # of the literal host id string (some ONTs don't number their
                        # single host "1", so matching on that exact string missed it).
                        for svc_idx3 in range(1, 5):
                            svc_key3 = f'service{svc_idx3}'
                            svc3 = result['wan_services'].get(svc_key3, {})
                            if svc3 and svc3.get('mode', '').startswith('Wan-IP') and not svc3.get('ip'):
                                svc3['ip'] = host_ip
                                break
            else:
                logger.debug(f"[live-detail] {iface}: ip-host command returned no usable data — raw: {iphost_out[:300]!r}")
            # Fallback: if no Wan-IP services found, try assigning to any active service
            if not any(s.get('ip') for s in result['wan_services'].values() if s):
                iphost_out2 = self._send_command(tn, f'show gpon remote-onu ip-host {iface}', timeout=15)
                if iphost_out2.strip() and 'Error' not in iphost_out2:
                    for line in iphost_out2.split('\n'):
                        ls = line.strip()
                        if ':' in ls:
                            k = ls.split(':', 1)[0].strip()
                            v = ls.split(':', 1)[1].strip()
                            if k == 'Current IP address' and v and v != '0.0.0.0' and '.' in v:
                                for svc_idx4 in range(1, 5):
                                    svc_key4 = f'service{svc_idx4}'
                                    svc4 = result['wan_services'].get(svc_key4, {})
                                    if svc4 and svc4.get('vlan') and not svc4.get('ip'):
                                        svc4['ip'] = v
                                        break
                                break

            # Note: Remote Access (security-mgmt) is NOT parsed from pon-onu-mng
            # because pon-onu-mng only has partial data (no protocol/ingress details).
            # Full data comes from 'show gpon remote-onu security-mgmt'.

            # ── 9. Get Remote Access from remote-onu security-mgmt ──
            # pon-onu-mng only has "security-mgmt 1 state enable mode forward" (no details)
            # The actual service list and ingress type come from: show gpon remote-onu security-mgmt
            sec_out = self._send_command(tn, f'show gpon remote-onu security-mgmt {iface}', timeout=10)
            if sec_out.strip() and 'Error' not in sec_out and 'Invalid' not in sec_out and 'No relate' not in sec_out:
                acl_entry = {}
                for line in sec_out.split('\n'):
                    ls = line.strip()
                    if ':' in ls:
                        k = ls.split(':', 1)[0].strip()
                        v = ls.split(':', 1)[1].strip()
                        if k == 'Service control index':
                            if acl_entry and acl_entry.get('acl_id'):
                                result['remote_access'].append(acl_entry)
                            acl_entry = {'acl_id': v}
                        elif k == 'Status':
                            acl_entry['state'] = v
                        elif k == 'Control mode':
                            acl_entry['mode'] = 'forward' if v in ('permit', 'forward') else 'block'
                        elif k == 'Service list':
                            acl_entry['service_list'] = v.strip()
                        elif k == 'Ingress type':
                            acl_entry['ingress_type'] = v.upper()
                        elif k == 'Start source IP':
                            acl_entry['start_ip'] = v
                        elif k == 'End source IP':
                            acl_entry['end_ip'] = v
                if acl_entry and acl_entry.get('acl_id'):
                    result['remote_access'].append(acl_entry)

            # Convert dedup dict to list (keep last entry per port)
            # Apply locked ports AFTER all vlan lines are parsed
            if eth_by_port:
                for port_num in eth_locked_ports:
                    if port_num in eth_by_port:
                        eth_by_port[port_num]['status'] = 'down'
                    else:
                        eth_by_port[port_num] = {
                            'gemport': port_num, 'status': 'down',
                            'mode': 'N/A', 'access_vlan': '--',
                            'dhcp_mode': 'Auto', 'changes': '0'
                        }
                result['eth_entries'] = [eth_by_port[k] for k in sorted(eth_by_port.keys(), key=int)]

            # ── 10. If no eth_entries from pon-onu-mng, build from gemport ──
            # Only map bridge services to LAN — WAN-IP/PPPoE/TR069 services use iphost, not LAN
            if not result['eth_entries'] and result['gemports']:
                # Determine which service indices use iphost (WAN services) vs bridge
                iphost_services = set()
                for l in cfg_ponmng.split('\n'):
                    ls = l.strip()
                    if ls.startswith('service ') and ' iphost ' in ls:
                        m = re.match(r'service\s+\S+\s+gemport\s+(\d+)\s+iphost\s+\d+', ls)
                        if m:
                            iphost_services.add(m.group(1))
                vport_vlan = {}
                for svc in result.get('services', []):
                    parts = svc.split()
                    vport = vlan = None
                    for i, p in enumerate(parts):
                        if p == 'vport' and i+1 < len(parts): vport = parts[i+1]
                        elif p == 'vlan' and i+1 < len(parts) and (i > 0 and parts[i-1] != 'user-vlan'): vlan = parts[i+1]
                    if vport and vlan: vport_vlan[vport] = vlan
                seen_gids = set()
                for gem in result['gemports']:
                    gp = gem.split()
                    gid = gp[1] if len(gp) > 1 else None
                    if gid and gid.isdigit() and 1 <= int(gid) <= 4 and gid not in seen_gids:
                        seen_gids.add(gid)
                        # Skip services that use iphost (WAN-IP/PPPoE/TR069) — they don't map to LAN
                        if gid in iphost_services:
                            result['eth_entries'].append({
                                'gemport': gid, 'status': 'down', 'mode': 'N/A',
                                'access_vlan': '--', 'dhcp_mode': 'Auto', 'changes': '0'
                            })
                        else:
                            vlan = vport_vlan.get(gid, '--')
                            result['eth_entries'].append({
                                'gemport': gid, 'status': 'up' if vlan != '--' else 'down',
                                'mode': 'Access' if vlan != '--' else 'N/A',
                                'access_vlan': vlan, 'dhcp_mode': 'Auto', 'changes': '0'
                            })

            # ── 10. Ensure WiFi entries ──
            # Only add defaults if NO wifi config found at all (neither ssid ctrl nor vlan port)
            has_real_ssid = any(not w.get('ssid_name', '').startswith('Wifi ') for w in result['wifi_entries'])
            if not result['wifi_entries']:
                # No WiFi config at all — show default Wifi 1 & 2
                result['wifi_entries'] = [
                    {'wifi_num': '1', 'ssid_name': 'Wifi 1', 'status': 'up', 'mode': 'DHCP From Onu', 'vlan': '', 'priority': '0'},
                    {'wifi_num': '2', 'ssid_name': 'Wifi 2', 'status': 'up', 'mode': 'DHCP From Onu', 'vlan': '', 'priority': '0'}
                ]
            elif not has_real_ssid and len(result['wifi_entries']) == 1:
                # Only 1 entry with generic name — add a second default
                existing_num = result['wifi_entries'][0].get('wifi_num', '1')
                missing_num = '2' if existing_num == '1' else '1'
                result['wifi_entries'].append({'wifi_num': missing_num, 'ssid_name': f'Wifi {missing_num}', 'status': 'up', 'mode': 'DHCP From Onu', 'vlan': '', 'priority': '0'})
            # Sort by wifi_num
            result['wifi_entries'].sort(key=lambda x: int(x.get('wifi_num', 1)))
            # Ensure every WiFi entry has ssid_auth_type — default to 'open' if no auth line was found
            for w in result['wifi_entries']:
                if not w.get('ssid_auth_type'):
                    w['ssid_auth_type'] = 'open'

            # ── 10b. Ensure Ethernet always has 4 LAN ports (R-Config always shows LAN 1-4) ──
            existing_eth = {e.get('gemport') for e in result['eth_entries']}
            for i in range(1, 5):
                gid = str(i)
                if gid not in existing_eth:
                    result['eth_entries'].append({
                        'gemport': gid, 'status': 'down', 'mode': 'N/A',
                        'access_vlan': '--', 'dhcp_mode': 'Auto', 'changes': '0'
                    })

            # ── 11. Full running config for Show Config button ──
            full_cfg_parts = []

            # Get OLT interface line (just this ONU's registration)
            olt_cfg = self._send_command(tn, f'show running-config interface {olt_iface}', timeout=10)
            if olt_cfg.strip():
                onu_reg_line = None
                for line in olt_cfg.split('\n'):
                    ls = line.strip()
                    if f'onu {onu_id}' in ls:
                        onu_reg_line = ls
                        break
                if onu_reg_line:
                    full_cfg_parts.append(f'interface {olt_iface}\n  {onu_reg_line}\n!')

            # Add ONU interface section (tcont, gemport, service-port)
            if cfg_interface.strip():
                iface_lines = []
                for line in cfg_interface.split('\n'):
                    ls = line.strip()
                    # Skip the 'interface gpon-onu...' header and '!' - we add our own
                    if ls and ls != '!' and not ls.startswith('interface gpon-onu'):
                        iface_lines.append('  ' + ls)
                if iface_lines:
                    full_cfg_parts.append(f'interface {iface}\n' + '\n'.join(iface_lines) + '\n!')

            # Add pon-onu-mng section
            if cfg_ponmng.strip():
                mng_lines = []
                for line in cfg_ponmng.split('\n'):
                    ls = line.strip()
                    # Skip the 'pon-onu-mng...' header - we add our own
                    if ls and ls != '!' and not ls.startswith('pon-onu-mng'):
                        mng_lines.append('  ' + ls)
                if mng_lines:
                    full_cfg_parts.append(f'pon-onu-mng {iface}\n' + '\n'.join(mng_lines) + '\n!')

            result['running_config_raw'] = '\n'.join(full_cfg_parts) if full_cfg_parts else f'(no running config for {iface})'

            # ── 13. Collect Total Bytes for traffic cache seeding ──
            intf_out = self._send_command(tn, f'show interface {iface}', timeout=10)
            in_sec = False; out_sec = False
            for line in intf_out.split('\n'):
                ls = line.strip()
                if 'Input:' in ls and 'Total' not in ls:
                    in_sec = True; out_sec = False
                elif 'Output:' in ls:
                    in_sec = False; out_sec = True
                elif ls.startswith('Bytes:'):
                    try:
                        val = int(ls.split(':', 1)[1].strip().split()[0])
                        if in_sec: result['input_bytes'] = val
                        elif out_sec: result['output_bytes'] = val
                    except: pass

            tn.write('exit\n'); tn.close()
        except Exception as e:
            logger.error(f"collect_onu_detail failed: {e}")
            try: tn.close()
            except: pass
        return result

    def collect_onu_history(self, frame, slot, port, onu_id):
        """Collect ONU event history (last 10 events: online/offline/dyinggasp).
        Uses 'show gpon onu history gpon-onu_X/Y/Z:N' or SNMP alarm log."""
        events = []
        tn = self._connect()
        if not tn: return events
        try:
            # Try gpon onu history command
            output = self._send_command(tn, f'show gpon onu history gpon-onu_{frame}/{slot}/{port}:{onu_id}', timeout=10)
            for line in output.split('\n'):
                ls = line.strip()
                if not ls or '---' in ls or 'History' in ls:
                    continue
                # Parse: "2026-06-10 20:41:10   Online" or "2026-06-04 14:16:43 DyingGasp"
                m = re.match(r'(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+(.*)', ls)
                if m:
                    events.append({'timestamp': m.group(1).strip(), 'status': m.group(2).strip()})
                else:
                    # Try alternate format: "Online  2026-06-10 20:41:10"
                    m2 = re.match(r'(\S+)\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})', ls)
                    if m2:
                        events.append({'timestamp': m2.group(2).strip(), 'status': m2.group(1).strip()})
            if not events:
                # Fallback: try to read from event-log
                output2 = self._send_command(tn, f'show gpon onu event-log gpon-onu_{frame}/{slot}/{port}:{onu_id}', timeout=10)
                for line in output2.split('\n'):
                    ls = line.strip()
                    m = re.match(r'(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+(.*)', ls)
                    if m:
                        events.append({'timestamp': m.group(1).strip(), 'status': m.group(2).strip()})
            tn.write('exit\n'); tn.close()
        except Exception as e:
            logger.error(f"collect_onu_history failed: {e}")
            try: tn.close()
            except: pass
        return events[:10]

    @staticmethod
    def _join_wrapped_lines(text):
        """Join continuation lines from OLT terminal-width wrapping.
        ZTE C320 wraps long lines at ~80 chars. Both indented and non-indented
        continuation lines need joining. Known config keywords start a new line.
        Covers both the pon-onu-mng section and the interface section (tcont/
        gemport/service-port) — used on both."""
        lines = text.split('\n')
        result = []
        # Known pon-onu-mng AND interface-section config keywords that start
        # a new line — anything NOT starting with one of these is treated as
        # a wrapped continuation of the previous line. A keyword missing here
        # would cause a genuinely separate config line to be wrongly merged
        # into the previous one instead of being recognized as its own line.
        config_keywords = (
            'vlan port ', 'interface eth ', 'tr069-mgmt', 'pppoe ', 'wan-ip ',
            'service ', 'service-port ', 'name ', 'description ', 'switchport ', 'wifi ',
            'security-mgmt', 'reboot', 'restore', 'firewall', 'igmp',
            'pon-onu-mng ', 'interface ', '!', 'end', 'ZXAN', '#',
            'ssid ctrl ', 'ssid auth ', 'interface wifi ', 'wan ',
            'tcont ', 'gemport ',
        )
        for line in lines:
            stripped = line.strip()
            if not result or not stripped:
                result.append(line)
                continue
            # Check if this line starts with a known config keyword
            starts_keyword = any(stripped.startswith(kw) for kw in config_keywords)
            if starts_keyword:
                result.append(line)
            else:
                # Continuation of a wrapped line. ZTE's terminal wraps at a
                # fixed column (~80 chars) with no regard for word
                # boundaries — it can cut in the middle of a single token,
                # e.g. "...username acs password ***" wraps as
                # "...username acs passwo" + "rd ***". Joining with an
                # inserted space (as if these were always two separate
                # words) corrupts exactly that case: the literal keyword
                # "password" then never appears in the reassembled line
                # (only "passwo" + " " + "rd"), silently breaking every
                # regex downstream that expects it — confirmed live: this
                # is why tr069_entries came back empty despite a valid
                # tr069-mgmt config, whenever the ACS URL/username/password
                # line happened to land past the wrap column. Concatenate
                # raw instead, with no inserted space — correct for a
                # mid-word cut.
                result[-1] = result[-1].rstrip() + stripped
        return '\n'.join(result)

    def collect_onu_traffic(self, frame, slot, port, onu_id):
        """Collect live traffic bandwidth for an ONU via Telnet.
        Returns dict with upstream/downstream rates parsed from OLT interface counters."""
        traffic = {'downstream_kbps': '0 Kbps', 'upstream_kbps': '0 Kbps'}
        tn = self._connect()
        if not tn: return traffic
        try:
            # Try to get ONU traffic from running interface stats
            output = self._send_command(tn, f'show gpon onu bandwidth gpon-onu_{frame}/{slot}/{port}:{onu_id}', timeout=10)
            for line in output.split('\n'):
                ls = line.strip()
                # Parse bandwidth output: "DBA Bandwidth: downstream ... upstream ..."
                if 'downstream' in ls.lower() or 'rx' in ls.lower():
                    m = re.search(r'(\d+[\.\d]*)\s*(Kbps|Mbps|kbps|mbps)', ls)
                    if m:
                        traffic['downstream_kbps'] = m.group(0)
                if 'upstream' in ls.lower() or 'tx' in ls.lower():
                    m = re.search(r'(\d+[\.\d]*)\s*(Kbps|Mbps|kbps|mbps)', ls)
                    if m:
                        traffic['upstream_kbps'] = m.group(0)
            # If no bandwidth command, try interface counters
            if traffic['downstream_kbps'] == '0 Kbps':
                output2 = self._send_command(tn, f'show gpon onu performance gpon-onu_{frame}/{slot}/{port}:{onu_id}', timeout=10)
                for line in output2.split('\n'):
                    ls = line.strip()
                    if 'rx-bps' in ls.lower() or 'downstream' in ls.lower():
                        m = re.search(r'(\d+[\.\d]*)\s*(Kbps|Mbps|kbps|mbps|bps)', ls)
                        if m: traffic['downstream_kbps'] = m.group(0)
                    if 'tx-bps' in ls.lower() or 'upstream' in ls.lower():
                        m = re.search(r'(\d+[\.\d]*)\s*(Kbps|Mbps|kbps|mbps|bps)', ls)
                        if m: traffic['upstream_kbps'] = m.group(0)
            tn.write('exit\n'); tn.close()
        except Exception as e:
            logger.error(f"collect_onu_traffic failed: {e}")
            try: tn.close()
            except: pass
        return traffic

    def _fetch_epon_uncfg_macs_snmp(self):
        """Fetch unconfigured EPON ONU MAC addresses via SNMP.
        Uses private ZTE EPON MIB table (onuRegisterMacAddr) at
        1.3.6.1.4.1.3902.1015.1010.1.7.14.1.2, which is the only known
        source (CLI or SNMP) that exposes MAC addresses for EPON ONUs
        that have not yet been registered on ZTE C320 firmware V2.1.0.
        Returns a list of (snmp_index, mac_hex) tuples sorted by index
        ascending (index order generally follows physical port order).
        """
        import asyncio as _asyncio
        results = []
        try:
            from pysnmp.hlapi.v1arch.asyncio import Slim, ObjectType, ObjectIdentity
        except Exception as e:
            logger.debug(f"pysnmp unavailable for EPON MAC SNMP fetch: {e}")
            return results

        oid_base = '1.3.6.1.4.1.3902.1015.1010.1.7.14.1.2'

        async def _walk():
            slim = Slim(1)
            cur = oid_base
            out = []
            try:
                for _ in range(64):
                    try:
                        ei, es, eidx, vb = await slim.next(
                            self.snmp_community, self.ip, self.snmp_port,
                            ObjectType(ObjectIdentity(cur)), timeout=5, retries=1)
                    except Exception:
                        break
                    if ei or es or not vb:
                        break
                    done = False
                    for var_bind in vb:
                        roid = str(var_bind[0])
                        if not roid.startswith(oid_base):
                            done = True
                            break
                        try:
                            ob = var_bind[1].asOctets() if hasattr(var_bind[1], 'asOctets') else None
                        except Exception:
                            ob = None
                        if not ob or len(ob) != 6:
                            done = True
                            break
                        mac_hex = ''.join(f'{b:02X}' for b in ob)
                        idx_suffix = roid[len(oid_base) + 1:]
                        out.append((idx_suffix, mac_hex))
                        cur = roid
                    if done:
                        break
            finally:
                slim.close()
            return out

        try:
            out = _asyncio.run(_walk())
            def _sort_key(item):
                parts = item[0].split('.')
                return tuple(int(p) for p in parts if p.isdigit())
            out.sort(key=_sort_key)
            results = out
        except Exception as e:
            logger.debug(f"EPON MAC SNMP walk failed: {e}")
        return results

    def collect_unregistered_onus(self):
        """Discover unconfigured ONUs matching oltc320 reference implementation.
        Uses 'show pon onu uncfg' (not 'show gpon onu uncfg') per ZTE C320 firmware 2.1+.
        Output format:
            OltIndex            Model                SN                 PW
            -----------------------------------------------------------------------
            gpon-olt_1/1/5      F670LV9.0            ZTEGDC79F447       GDC79F447
        """
        import re as _re
        onus = []
        tn = self._connect()
        if not tn: return onus
        try:
            # Try 'show pon onu uncfg' first (oltc320 reference, firmware 2.1+)
            output = self._send_command(tn, 'show pon onu uncfg')
            # Clean telnet IAC bytes and control characters
            output = output.replace('\x00', '').replace('\xff', '')
            output = _re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', output)

            # If first command fails or returns empty, fallback to 'show gpon onu uncfg'
            if not output.strip() or 'error' in output.lower() or '%code' in output.lower():
                output = self._send_command(tn, 'show gpon onu uncfg')
                output = output.replace('\x00', '').replace('\xff', '')
                output = _re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', output)

            logger.info(f"[uncfg raw] {output[:500]}")

            if not output.strip() or 'no unconfigured' in output.lower() or 'no related' in output.lower():
                # GPON scan found nothing — skip GPON parsing but continue to EPON scan
                output = ''

            for line in output.split('\n'):
                line = line.strip('\r').strip()
                if not line:
                    continue
                # Skip header/separator lines
                if '---' in line or '===' in line:
                    continue
                ll = line.lower()
                if 'oltindex' in ll or 'onuindex' in ll or 'f/s/p' in ll or 'onuid' in ll or 'onutype' in ll:
                    continue
                if ll.startswith('pon port') or ll.startswith('slot') or ll.startswith('no '):
                    continue

                # Format 1 (oltc320 reference): "gpon-olt_1/1/5    F670LV9.0    ZTEGDC79F447    GDC79F447"
                # Columns: OltIndex, Model, SN, PW (password/code)
                if 'gpon-olt' in ll or 'gpon_olt' in ll:
                    match = _re.search(r'gpon[_-]olt[_-](\d+/\d+/\d+)\s+(\S+)\s+(\S+)', line)
                    if match:
                        pon_port = match.group(1)
                        model_or_sn = match.group(2)
                        sn_or_model = match.group(3)
                        # Determine which is SN and which is model
                        # SN usually starts with vendor prefix (ZTEG, HWTC, FHTT, etc.)
                        # Model is like F670LV9.0, EG8041V5, HG8245H5, etc.
                        sn_match = _re.match(r'^[A-Z]{4}[0-9A-Fa-f]{4,}', model_or_sn)
                        if sn_match:
                            sn = model_or_sn
                            model = sn_or_model
                        else:
                            sn = sn_or_model
                            model = model_or_sn
                        if sn and len(sn) >= 8:
                            onus.append({
                                'pon_port': pon_port,
                                'sn': sn,
                                'vendor': detect_vendor_from_sn(sn),
                                'model': model if not _re.match(r'^[A-Z]{4}[0-9A-Fa-f]+$', model) else '',
                            })

                # Format 1b (EPON): "epon-olt_1/2/1    F670LV9.0    ZTEGDC79F447    GDC79F447"
                # Also handles: "epon-olt_1/2/8    HWTC-245C    N/A    N/A" (SN not available)
                elif 'epon-olt' in ll or 'epon_olt' in ll:
                    match = _re.search(r'epon[_-]olt[_-](\d+/\d+/\d+)\s+(\S+)\s+(\S+)', line)
                    if match:
                        pon_port = match.group(1)
                        model_or_sn = match.group(2)
                        sn_or_model = match.group(3)
                        sn_match = _re.match(r'^[A-Z]{4}[0-9A-Fa-f]{4,}', model_or_sn)
                        if sn_match:
                            sn = model_or_sn
                            model = sn_or_model
                        else:
                            sn = sn_or_model
                            model = model_or_sn
                        # EPON ONUs may use MAC address as SN (12 hex chars, no vendor prefix)
                        if not sn_match and len(model_or_sn) == 12 and _re.match(r'^[0-9A-Fa-f]{12}$', model_or_sn):
                            sn = model_or_sn
                            model = sn_or_model
                        # EPON uncfg often shows N/A for SN — still include the ONU
                        # Use generated SN from port if SN is N/A or too short
                        if not sn or sn.upper() == 'N/A' or len(sn) < 8:
                            sn = f'EPON-{pon_port.replace("/", "-")}'
                        # Clean model: remove N/A
                        if model and model.upper() == 'N/A':
                            model = ''
                        onus.append({
                            'pon_port': pon_port,
                            'sn': sn,
                            'vendor': detect_vendor_from_sn(sn) if _re.match(r'^[A-Z]{4}', sn) else 'Unknown',
                            'model': model if not _re.match(r'^[A-Z]{4}[0-9A-Fa-f]+$', model) else '',
                            'is_epon': True,
                        })

                # Format 2: "gpon-onu_1/1/5:1  ZTEGDC79F447  unknown" (show gpon onu uncfg)
                elif 'gpon-onu' in ll or 'gpon_onu' in ll:
                    parts = line.split()
                    if len(parts) >= 2:
                        onu_match = _re.search(r'gpon-onu_(\d+/\d+/\d+):(\d+)', parts[0])
                        if onu_match:
                            pon_port = onu_match.group(1)
                            onu_id_val = int(onu_match.group(2))
                            sn = parts[1] if len(parts) > 1 else ''
                            if sn and len(sn) >= 8:
                                onus.append({
                                    'pon_port': pon_port,
                                    'sn': sn,
                                    'vendor': detect_vendor_from_sn(sn),
                                    'model': '',
                                    'onu_id': onu_id_val,
                                })

                # Format 2b: "epon-onu_1/2/1:1  ZTEGDC79F447  unknown" (EPON uncfg)
                elif 'epon-onu' in ll or 'epon_onu' in ll:
                    parts = line.split()
                    if len(parts) >= 2:
                        onu_match = _re.search(r'epon-onu_(\d+/\d+/\d+):(\d+)', parts[0])
                        if onu_match:
                            pon_port = onu_match.group(1)
                            onu_id_val = int(onu_match.group(2))
                            sn = parts[1] if len(parts) > 1 else ''
                            # EPON may use MAC as SN (12 hex chars)
                            if sn and len(sn) >= 8:
                                onus.append({
                                    'pon_port': pon_port,
                                    'sn': sn,
                                    'vendor': detect_vendor_from_sn(sn) if _re.match(r'^[A-Z]{4}', sn) else 'Unknown',
                                    'model': '',
                                    'onu_id': onu_id_val,
                                    'is_epon': True,
                                })

                # Format 3: Table with pipes
                elif '|' in line:
                    parts = [p.strip() for p in line.split('|')]
                    if len(parts) >= 3:
                        pon_port = parts[1].strip()
                        sn = parts[2].strip()
                        model = parts[3].strip() if len(parts) > 3 and parts[3].strip() not in ('-', '') else ''
                        if sn and len(sn) >= 8:
                            onus.append({
                                'pon_port': pon_port,
                                'sn': sn,
                                'vendor': detect_vendor_from_sn(sn),
                                'model': model,
                            })

            # ─── EPON uncfg scan ───
            # 'show pon onu uncfg' and 'show gpon onu uncfg' only return GPON ONUs.
            # EPON unconfigured ONUs require 'show epon onu uncfg'.
            try:
                epon_output = self._send_command(tn, 'show epon onu uncfg', timeout=15)
                epon_output = epon_output.replace('\x00', '').replace('\xff', '')
                epon_output = _re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', epon_output)
                if 'invalid input' in epon_output.lower() or 'error 20200' in epon_output.lower():
                    logger.debug(f"[epon uncfg] OLT has no EPON cards, skipping")
                else:
                    logger.info(f"[epon uncfg raw] {epon_output[:500]}")

                if epon_output.strip() and 'no unconfigured' not in epon_output.lower() and 'no related' not in epon_output.lower() and 'invalid input' not in epon_output.lower() and 'error 20200' not in epon_output.lower():
                    for line in epon_output.split('\n'):
                        line = line.strip('\r').strip()
                        if not line:
                            continue
                        if '---' in line or '===' in line:
                            continue
                        ll = line.lower()
                        if 'oltindex' in ll or 'onuindex' in ll or 'f/s/p' in ll or 'onuid' in ll or 'onutype' in ll:
                            continue
                        if ll.startswith('pon port') or ll.startswith('slot') or ll.startswith('no '):
                            continue

                        # Format: "epon-olt_1/2/1    F670LV9.0    ZTEGDC79F447    GDC79F447"
                        if 'epon-olt' in ll or 'epon_olt' in ll:
                            match = _re.search(r'epon[_-]olt[_-](\d+/\d+/\d+)\s+(\S+)\s+(\S+)', line)
                            if match:
                                pon_port = match.group(1)
                                model_or_sn = match.group(2)
                                sn_or_model = match.group(3)
                                sn_match = _re.match(r'^[A-Z]{4}[0-9A-Fa-f]{4,}', model_or_sn)
                                if sn_match:
                                    sn = model_or_sn
                                    model = sn_or_model
                                else:
                                    sn = sn_or_model
                                    model = model_or_sn
                                # EPON ONUs may use MAC address as SN (12 hex chars, no vendor prefix)
                                if not sn_match and len(model_or_sn) == 12 and _re.match(r'^[0-9A-Fa-f]{12}$', model_or_sn):
                                    sn = model_or_sn
                                    model = sn_or_model
                                if sn and len(sn) >= 8:
                                    onus.append({
                                        'pon_port': pon_port,
                                        'sn': sn,
                                        'vendor': detect_vendor_from_sn(sn) if _re.match(r'^[A-Z]{4}', sn) else 'Unknown',
                                        'model': model if not _re.match(r'^[A-Z]{4}[0-9A-Fa-f]+$', model) else '',
                                        'is_epon': True,
                                    })

                        # Format: "epon-onu_1/2/1:1  ZTEGDC79F447  unknown"
                        elif 'epon-onu' in ll or 'epon_onu' in ll:
                            parts = line.split()
                            if len(parts) >= 2:
                                onu_match = _re.search(r'epon-onu_(\d+/\d+/\d+):(\d+)', parts[0])
                                if onu_match:
                                    pon_port = onu_match.group(1)
                                    onu_id_val = int(onu_match.group(2))
                                    sn = parts[1] if len(parts) > 1 else ''
                                    # EPON may use MAC as SN (12 hex chars)
                                    if sn and len(sn) >= 8:
                                        onus.append({
                                            'pon_port': pon_port,
                                            'sn': sn,
                                            'vendor': detect_vendor_from_sn(sn) if _re.match(r'^[A-Z]{4}', sn) else 'Unknown',
                                            'model': '',
                                            'onu_id': onu_id_val,
                                            'is_epon': True,
                                        })
            except Exception as e:
                logger.debug(f"EPON uncfg scan failed: {e}")

            # ─── Enrich EPON uncfg ONUs with MAC from 'show epon onu state' ───
            # EPON uncfg output often shows N/A for SN. Try to get the real MAC
            # from 'show epon onu state' which shows all EPON ONUs including unregistered ones.
            epon_uncfg_onus = [o for o in onus if o.get('is_epon') and o['sn'].startswith('EPON-')]
            if epon_uncfg_onus:
                try:
                    state_output = self._send_command(tn, 'show epon onu state', timeout=20)
                    state_output = state_output.replace('\x00', '').replace('\xff', '')
                    state_output = _re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', state_output)
                    logger.info(f"[epon state raw] {state_output[:800]}")

                    # Parse: "epon-onu_1/2/8:1   offline   unknown   543e.6496.f469"
                    port_mac_map = {}  # pon_port → mac
                    for line in state_output.split('\n'):
                        line = line.strip()
                        if not line or line.startswith('---') or line.startswith('OnuIndex'):
                            continue
                        m = _re.match(r'epon-onu_(\d+/\d+/\d+):(\d+)\s+(\S+)\s+(\S+)\s+(\S+)', line)
                        if m:
                            pon_port = m.group(1)
                            reg_mac = m.group(5)
                            mac_clean = reg_mac.replace('.', '').upper() if reg_mac and reg_mac != '0000.0000.0000' else ''
                            if mac_clean:
                                port_mac_map[pon_port] = mac_clean

                    # Try SNMP first — ZTE C320 V2.1.0 EPON firmware does not expose
                    # uncfg ONU MACs via any CLI command, but the private MIB table
                    # onuRegisterMacAddr (.1015.1010.1.7.14.1.2) does have them.
                    still_missing = [o for o in epon_uncfg_onus if o['pon_port'] not in port_mac_map]
                    if still_missing:
                        try:
                            snmp_macs = self._fetch_epon_uncfg_macs_snmp()
                        except Exception as e:
                            snmp_macs = []
                            logger.debug(f"EPON MAC SNMP enrichment failed: {e}")
                        if snmp_macs and len(snmp_macs) == len(still_missing):
                            still_missing_sorted = sorted(still_missing, key=lambda o: tuple(
                                int(p) for p in o['pon_port'].split('/')))
                            for o, (idx, mac) in zip(still_missing_sorted, snmp_macs):
                                port_mac_map[o['pon_port']] = mac
                                logger.info(f"[epon uncfg] SNMP MAC {mac} matched to port {o['pon_port']} (snmp_index={idx})")
                        elif snmp_macs:
                            logger.warning(f"[epon uncfg] SNMP returned {len(snmp_macs)} MAC(s) but {len(still_missing)} uncfg ONU(s) missing MAC — ambiguous, skipping auto-match")

                    # For each EPON uncfg ONU still missing a MAC, try per-port commands
                    for o in epon_uncfg_onus:
                        pon_port = o['pon_port']
                        if pon_port in port_mac_map:
                            continue
                        try:
                            # Try per-port uncfg first (may show MAC)
                            port_out = self._send_command(tn, f'show epon onu uncfg epon-olt_{pon_port}', timeout=15)
                            port_out = port_out.replace('\x00', '').replace('\xff', '')
                            port_out = _re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', port_out)
                            logger.info(f"[epon uncfg port {pon_port}] {port_out[:500]}")
                            for line in port_out.split('\n'):
                                line = line.strip()
                                if not line or line.startswith('---') or 'OltIndex' in line:
                                    continue
                                # Look for MAC pattern (xxxx.xxxx.xxxx or 12 hex chars)
                                mac_m = _re.search(r'([0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4})', line)
                                if mac_m:
                                    mac_clean = mac_m.group(1).replace('.', '').upper()
                                    if mac_clean != '000000000000':
                                        port_mac_map[pon_port] = mac_clean
                                else:
                                    mac_m2 = _re.search(r'\b([0-9A-Fa-f]{12})\b', line)
                                    if mac_m2:
                                        mac_clean = mac_m2.group(1).upper()
                                        if mac_clean != '000000000000':
                                            port_mac_map[pon_port] = mac_clean

                            # If still no MAC, try per-port state
                            if pon_port not in port_mac_map:
                                port_out2 = self._send_command(tn, f'show epon onu state epon-olt_{pon_port}', timeout=15)
                                port_out2 = port_out2.replace('\x00', '').replace('\xff', '')
                                port_out2 = _re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', port_out2)
                                logger.info(f"[epon state port {pon_port}] {port_out2[:500]}")
                                for line in port_out2.split('\n'):
                                    line = line.strip()
                                    if not line or line.startswith('---') or line.startswith('OnuIndex'):
                                        continue
                                    m = _re.match(r'epon-onu_(\d+/\d+/\d+):(\d+)\s+(\S+)\s+(\S+)\s+(\S+)', line)
                                    if m:
                                        pp = m.group(1)
                                        reg_mac = m.group(5)
                                        mac_clean = reg_mac.replace('.', '').upper() if reg_mac and reg_mac != '0000.0000.0000' else ''
                                        if mac_clean:
                                            port_mac_map[pp] = mac_clean
                        except Exception as e:
                            logger.debug(f"Per-port enrichment {pon_port}: {e}")

                    # Replace generated SNs with real MACs
                    for o in epon_uncfg_onus:
                        mac = port_mac_map.get(o['pon_port'])
                        if mac:
                            o['sn'] = mac
                            logger.info(f"[epon uncfg] Replaced generated SN with MAC {mac} for port {o['pon_port']}")
                        else:
                            logger.info(f"[epon uncfg] No MAC found for port {o['pon_port']}, using fallback SN {o['sn']}")
                except Exception as e:
                    logger.debug(f"EPON state enrichment failed: {e}")

            # Deduplicate by SN
            seen = set()
            unique = []
            for o in onus:
                if o['sn'] not in seen:
                    seen.add(o['sn'])
                    unique.append(o)
            onus = unique

            logger.info(f"[uncfg parsed] Found {len(onus)} unconfigured ONU(s)")
            tn.write('exit\n'); tn.close()
        except Exception as e:
            logger.error(f"Unregistered ONU failed: {e}")
            try: tn.close()
            except: pass
        return onus

    def get_next_available_onu_id(self, frame, slot, port, is_epon=False):
        """Get next available ONU ID on a PON port.
        GPON: Parses 'show gpon onu baseinfo gpon-olt_X/Y/Z' to find used IDs.
        EPON: Parses 'show epon onu state epon-olt_X/Y/Z' to find used IDs.
        Returns first free (1-128).
        """
        import re as _re
        tn = self._connect()
        if not tn: return None
        try:
            if is_epon:
                cmd = f'show epon onu state epon-olt_{frame}/{slot}/{port}'
                pattern = r'epon-onu_\d+/\d+/\d+:(\d+)'
            else:
                cmd = f'show gpon onu baseinfo gpon-olt_{frame}/{slot}/{port}'
                pattern = r'gpon-onu_\d+/\d+/\d+:(\d+)'
            output = self._send_command(tn, cmd, timeout=15)
            tn.write('exit\n'); tn.close()

            used_ids = set()
            for line in output.split('\n'):
                m = _re.search(pattern, line)
                if m:
                    used_ids.add(int(m.group(1)))

            # Find first available ID (1-128)
            for onu_id in range(1, 129):
                if onu_id not in used_ids:
                    return onu_id
            return None  # All 128 slots used
        except Exception as e:
            logger.error(f"get_next_available_onu_id failed: {e}")
            try: tn.close()
            except: pass
            return None

    def collect_all_onus(self):
        """Collect ALL ONU data via Telnet as primary source.
        Uses baseinfo for SN, detail-info for name/desc, state for status."""
        onus = []
        tn = self._connect()
        if not tn:
            logger.warning("Telnet collect_all_onus: could not connect")
            return onus

        try:
            # Step 1: Discover GPON and EPON card slots from 'show card'
            # Format: Rack Shelf Slot CfgType RealType Port HardVer SoftVer Status
            # Example: 1 1 1 GTGO GTGOG 8 V1.0.0 V2.1.0 INSERVICE
            #          1 1 2 ETGO ETGOD 8 V1.0.0 V2.1.0 INSERVICE
            output = self._send_command(tn, 'show card')
            gpon_cards = []
            epon_cards = []
            for line in output.split('\n'):
                line = line.strip()
                if not line or line.startswith('-') or line.startswith('Rack') or line.startswith('Slot'):
                    continue
                parts = line.split()
                if len(parts) >= 6:
                    try:
                        rack = int(parts[0])
                        shelf = int(parts[1])
                        slot = int(parts[2])
                        cfg_type = parts[3]
                        port_count = int(parts[5]) if parts[5].isdigit() else 16
                        # GPON card types: GTGH, GTGHG, GTGO, GTGOG, etc.
                        if cfg_type.upper().startswith('GTG'):
                            gpon_cards.append({'frame': rack, 'slot': slot, 'ports': port_count})
                        # EPON card types: ETGO, ETGOD, etc.
                        elif cfg_type.upper().startswith('ETG') and 'OFFLINE' not in line.upper():
                            epon_cards.append({'frame': rack, 'slot': slot, 'ports': port_count})
                    except (ValueError, IndexError):
                        continue

            # Build PON port list from GPON cards
            pon_ports = []
            for card in gpon_cards:
                for port in range(1, card['ports'] + 1):
                    pon_ports.append((card['frame'], card['slot'], port))
            logger.info(f"  Found {len(gpon_cards)} GPON cards, {len(pon_ports)} PON ports")
            logger.info(f"  Found {len(epon_cards)} EPON cards")

            # Step 2: Get baseinfo (SN + onu_id) per port
            onu_list = []
            for frame, slot, port in pon_ports:
                cmd = f'show gpon onu baseinfo gpon-olt_{frame}/{slot}/{port}'
                try:
                    output = self._send_command(tn, cmd, timeout=15)
                    for line in output.split('\n'):
                        line = line.strip()
                        if 'gpon-onu_' not in line: continue
                        m = re.search(r'gpon-onu_\d+/\d+/(\d+):(\d+)', line)
                        if m:
                            onu_id = int(m.group(2))
                            sn_match = re.search(r'SN:([A-Za-z0-9]+)', line)
                            sn = sn_match.group(1) if sn_match else ''
                            onu_list.append({
                                'frame': frame, 'slot': slot, 'port': port,
                                'onu_id': onu_id,
                                'onu_index': compute_onu_index(frame, slot, port, onu_id),
                                'serial_number': sn,
                                'name': '', 'description': '', 'pppoe': '',
                                'status': 'offline', 'actual_type': '',
                                'rx_power': None, 'tx_power': None, 'distance': None,
                                'last_dereg_reason': '', 'oper_state': 0, 'reg_status': 0,
                            })
                except Exception as e:
                    logger.debug(f"baseinfo {frame}/{slot}/{port}: {e}")

            # Step 3: Get state per port for status
            for frame, slot, port in pon_ports:
                cmd = f'show gpon onu state gpon-olt_{frame}/{slot}/{port}'
                try:
                    output = self._send_command(tn, cmd, timeout=15)
                    state_map = {}
                    for line in output.split('\n'):
                        line = line.strip()
                        if not line or '---' in line or line.startswith('OnuIndex'): continue
                        if line.startswith('ONU'): continue  # skip "ONU Number: X/Y" summary
                        parts = line.split()
                        if len(parts) >= 4:
                            try:
                                onu_idx = parts[0]
                                if '/' in onu_idx and ':' in onu_idx:
                                    oid = int(onu_idx.split(':')[-1])
                                    phase = parts[3].lower() if len(parts) > 3 else ''
                                    if 'working' in phase:
                                        state_map[oid] = 'online'
                                    elif 'logging' in phase or 'active' in phase:
                                        state_map[oid] = 'online'
                                    elif 'dyinggasp' in phase:
                                        state_map[oid] = 'dyinggasp'
                                    elif 'los' in phase:
                                        state_map[oid] = 'los'
                                    else:
                                        state_map[oid] = 'offline'
                            except ValueError:
                                continue
                    for onu in onu_list:
                        if onu['slot'] == slot and onu['port'] == port and onu['onu_id'] in state_map:
                            onu['status'] = state_map[onu['onu_id']]
                except Exception as e:
                    logger.debug(f"state {frame}/{slot}/{port}: {e}")

            # Step 4: Get name, description from detail-info
            # Process up to 128 ONUs per port (ZTE C320 GPON max)
            port_groups = {}
            for onu in onu_list:
                k = (onu['frame'], onu['slot'], onu['port'])
                if k not in port_groups: port_groups[k] = []
                port_groups[k].append(onu)

            for (frame, slot, port), p_onus in port_groups.items():
                for onu in p_onus[:128]:
                    cmd = f'show gpon onu detail-info gpon-onu_{frame}/{slot}/{port}:{onu["onu_id"]}'
                    try:
                        output = self._send_command(tn, cmd, timeout=8)
                        for line in output.split('\n'):
                            line = line.strip()
                            if line.startswith('Name:') and not onu.get('name'):
                                onu['name'] = line.split(':', 1)[1].strip()
                            elif line.startswith('Description:') and not onu.get('description'):
                                onu['description'] = line.split(':', 1)[1].strip()
                            elif line.startswith('Serial number:') and not onu.get('serial_number'):
                                onu['serial_number'] = line.split(':', 1)[1].strip()
                            elif 'ONU Distance:' in line:
                                dm = re.search(r'(\d+)', line)
                                if dm:
                                    onu['distance'] = int(dm.group(1))
                    except Exception as e:
                        logger.debug(f"detail {frame}/{slot}/{port}:{onu['onu_id']}: {e}")

            # Step 4b: Get ONU hardware model via 'show gpon remote-onu equip'
            # Uses OMCI to read Equipment ID directly from ONU — works on V2.1.0+
            # Offline ONUs won't respond; errors are caught silently
            _bad_models = {'', 'n/a', 'none', 'unknown', 'null', '-', 'not set', 'all', 'czte',
                           'zte', 'huawei', 'fiberhome', 'alcatel-lucent', 'eci', 'hsgq', 'raisecom',
                           'bdcom', 'c-data', 'vsol', 'dasan'}
            for (frame, slot, port), p_onus in port_groups.items():
                for onu in p_onus[:128]:
                    cmd = f'show gpon remote-onu equip gpon-onu_{frame}/{slot}/{port}:{onu["onu_id"]}'
                    try:
                        output = self._send_command(tn, cmd, timeout=10)
                        if '%Error' in output or 'Invalid' in output:
                            continue
                        for line in output.split('\n'):
                            line = line.strip()
                            if (line.startswith('Equipment ID:') or line.startswith('Model:')) and ':' in line:
                                val = line.split(':', 1)[1].strip()
                                if val.lower() not in _bad_models:
                                    onu['actual_type'] = val
                                    break
                    except Exception as e:
                        logger.debug(f"remote-onu equip {frame}/{slot}/{port}:{onu['onu_id']}: {e}")

            # Step 4c: Get OLT RX power via 'show pon power attenuation' (accurate source)
            # SNMP OID .18 gives wrong values on ZTE C320 V2.1.0 — Telnet is ground truth
            # (verified: Telnet 'up Rx' matches rConfig 'Get Status' values exactly)
            for (frame, slot, port), p_onus in port_groups.items():
                for onu in p_onus[:128]:
                    iface_pw = f'gpon-onu_{frame}/{slot}/{port}:{onu["onu_id"]}'
                    try:
                        pw_out = self._send_command(tn, f'show pon power attenuation {iface_pw}', timeout=8)
                        if pw_out and '%Error' not in pw_out and 'Invalid' not in pw_out and 'Incomplete' not in pw_out:
                            for line in pw_out.split('\n'):
                                ls = line.strip()
                                ll = ls.lower()
                                if ll.startswith('up'):
                                    rx_m = re.search(r'Rx\s*:\s*([-]?\d+\.?\d*)', ls)
                                    tx_m = re.search(r'Tx\s*:\s*([-]?\d+\.?\d*)', ls)
                                    if rx_m: onu['rx_power'] = float(rx_m.group(1))    # OLT RX upstream
                                    if tx_m: onu['tx_power'] = float(tx_m.group(1))    # ONU TX upstream
                                elif ll.startswith('down'):
                                    rx_m = re.search(r'Rx\s*:\s*([-]?\d+\.?\d*)', ls)
                                    if rx_m: onu['onu_rx_power'] = float(rx_m.group(1)) # ONU RX downstream
                    except Exception as e:
                        logger.debug(f"power attenuation {iface_pw}: {e}")

            # Step 4d: Get PPPoE username from global running-config pon-onu-mng sections
            # 'show running-config' contains blocks like:
            #   pon-onu-mng gpon-onu_1/1/5:1
            #     ...
            #     pppoe 1 nat enable user server2 password salfanet
            #     !
            try:
                global_cfg = self._send_command_idle(tn, 'show running-config')
                if global_cfg and '%Error' not in global_cfg:
                    # Parse pon-onu-mng blocks to extract PPPoE per ONU
                    current_iface = None
                    for line in global_cfg.split('\n'):
                        ls = line.strip()
                        if ls.startswith('pon-onu-mng gpon-onu_'):
                            # Extract frame/slot/port/onu_id from interface name
                            m = re.match(r'pon-onu-mng gpon-onu_(\d+)/(\d+)/(\d+):(\d+)', ls)
                            if m:
                                current_iface = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
                            else:
                                current_iface = None
                        elif ls == '!' or ls.startswith('interface ') or ls.startswith('pon-onu-mng '):
                            current_iface = None
                        elif current_iface and ls.startswith('pppoe ') and ' user ' in ls and ' password ' in ls:
                            m = re.match(r'pppoe\s+\d+\s+nat\s+\S+\s+user\s+(\S+)\s+password\s+(\S+)', ls)
                            if m:
                                f, s, p, oid = current_iface
                                # Find matching ONU in onu_list
                                for onu in onu_list:
                                    if (onu.get('frame') == f and onu.get('slot') == s and
                                        onu.get('port') == p and onu.get('onu_id') == oid):
                                        onu['pppoe'] = m.group(1)
                                        break
            except Exception as e:
                logger.debug(f"global running-config pppoe parse: {e}")

            # Step 5: Fallback — use vendor name from SN prefix when model still unavailable
            for onu in onu_list:
                sn = onu.get('serial_number', '')
                if not onu.get('actual_type') and sn:
                    vendor = detect_vendor_from_sn(sn)
                    if vendor and vendor != 'Unknown':
                        onu['actual_type'] = vendor

            # Step 6: Collect EPON ONUs (if any EPON cards exist)
            if epon_cards:
                epon_onus = self._collect_epon_onus(tn, epon_cards)
                onu_list.extend(epon_onus)
                logger.info(f"  EPON: collected {len(epon_onus)} ONUs")

            onus = onu_list
            tn.write('exit\n')
            tn.close()
        except Exception as e:
            logger.error(f"collect_all_onus failed: {e}")
            try: tn.close()
            except: pass

        return onus

    def _collect_epon_onus(self, tn, epon_cards):
        """Collect EPON ONUs via 'show epon onu state' + running-config + optical info.
        EPON ONUs use MAC address instead of serial number.
        RX/TX power collected via 'show epon onu optical-info'."""
        epon_onus = []

        # Step 1: ONU states. C300 (V2.1.0) requires the interface:
        #   show epon onu state epon-olt_1/8/1   (the global form is rejected)
        # C320 accepts the global form, so it stays as fallback.
        # Output format:
        # OnuIndex               OnlineStatus  OamStatus   RegMac
        # epon-onu_1/8/1:1       Online       complete     64f8.8ab3.42b7
        # epon-onu_1/8/1:5       Power Off    idle         0000.0000.0000
        outputs = []
        for card in epon_cards:
            for port in range(1, card['ports'] + 1):
                try:
                    out = self._send_command(
                        tn, f"show epon onu state epon-olt_{card['frame']}/{card['slot']}/{port}", timeout=20)
                    if out and 'epon-onu_' in out:
                        outputs.append(out)
                except Exception as e:
                    logger.debug(f"epon onu state port {card['slot']}/{port}: {e}")
        if not outputs:
            try:
                outputs.append(self._send_command(tn, 'show epon onu state', timeout=20))
            except Exception as e:
                logger.debug(f"epon onu state failed: {e}")
                return epon_onus

        seen = set()
        for state_output in outputs:
          for line in state_output.split('\n'):
            line = line.strip()
            if not line or line.startswith('---') or line.startswith('OnuIndex') or line.startswith('ONU Number'):
                continue
            m = re.match(r'epon-onu_(\d+)/(\d+)/(\d+):(\d+)\s+(Power\s+Off|\S+)\s+(\S+)\s+(\S+)', line)
            if m:
                frame = int(m.group(1))
                slot = int(m.group(2))
                port = int(m.group(3))
                onu_id = int(m.group(4))
                if (frame, slot, port, onu_id) in seen:
                    continue
                seen.add((frame, slot, port, onu_id))
                online_status = m.group(5).lower()
                reg_mac = m.group(7)

                # Map status
                if 'online' in online_status:
                    status = 'online'
                elif 'power' in online_status or 'off' in online_status:
                    status = 'offline'
                elif 'los' in online_status:
                    status = 'los'
                elif 'dying' in online_status:
                    status = 'dyinggasp'
                else:
                    status = 'offline'

                # Use MAC as serial_number substitute (EPON doesn't have SN)
                mac_ok = re.fullmatch(r'[0-9a-fA-F]{4}\.[0-9a-fA-F]{4}\.[0-9a-fA-F]{4}', reg_mac or '')
                mac_clean = reg_mac.replace('.', '').upper() if mac_ok and reg_mac != '0000.0000.0000' else ''

                epon_onus.append({
                    'frame': frame, 'slot': slot, 'port': port,
                    'onu_id': onu_id,
                    'onu_index': compute_onu_index(frame, slot, port, onu_id),
                    'serial_number': mac_clean,
                    'name': '', 'description': '', 'pppoe': '',
                    'status': status, 'actual_type': '',
                    'rx_power': None, 'tx_power': None, 'distance': None,
                    'last_dereg_reason': '', 'oper_state': 0, 'reg_status': 0,
                    'card_type': 'epon',
                })

        if not epon_onus:
            return epon_onus

        # Step 1b: Get ONU types from PON port running-config
        # show running-config interface epon-olt_1/2/2
        # Output:
        # interface epon-olt_1/2/2
        #   no shutdown
        #   linktrap disable
        #   p2p mode group
        #   onu 1 type ALL-EPON mac 543e.6496.f469 ip-cfg static
        #   onu 2 type ALL-EPON mac 002f.d94d.a599 ip-cfg static
        epon_type_map = {}  # (slot, port, onu_id) -> type_name
        seen_ports = set()
        for onu in epon_onus:
            port_key = (onu['frame'], onu['slot'], onu['port'])
            if port_key in seen_ports:
                continue
            seen_ports.add(port_key)
            olt_iface = f"epon-olt_{onu['frame']}/{onu['slot']}/{onu['port']}"
            try:
                olt_cfg = self._send_command(tn, f'show running-config interface {olt_iface}', timeout=8)
                if olt_cfg and '%Error' not in olt_cfg:
                    for line in olt_cfg.split('\n'):
                        ls = line.strip()
                        # onu 1 type ALL-EPON mac 543e.6496.f469 ip-cfg static
                        tm = re.match(r'onu\s+(\d+)\s+type\s+(\S+)\s+mac\s+(\S+)', ls)
                        if tm:
                            oid = int(tm.group(1))
                            type_name = tm.group(2)
                            epon_type_map[(onu['slot'], onu['port'], oid)] = type_name
            except Exception as e:
                logger.debug(f"epon olt running-config {olt_iface}: {e}")

        # Apply ONU type
        for onu in epon_onus:
            type_key = (onu['slot'], onu['port'], onu['onu_id'])
            if type_key in epon_type_map:
                onu['onu_type'] = epon_type_map[type_key]

        # Step 2: Get name/description from running-config per ONU
        # show running-config interface epon-onu_1/2/2:1
        # Output:
        # interface epon-onu_1/2/2:1
        #   property description $$Sienny$$Jl. Cepaka
        #   ems-autocfg-request disable
        #   sla-profile EPON vport 1
        #   encrypt direction downstream  enable  vport 1
        #   service-port 1 vport 1 user-vlan 110 vlan 110
        for onu in epon_onus:
            iface = f"epon-onu_{onu['frame']}/{onu['slot']}/{onu['port']}:{onu['onu_id']}"
            try:
                cfg_out = self._send_command(tn, f'show running-config interface {iface}', timeout=8)
                if cfg_out and '%Error' not in cfg_out:
                    for line in cfg_out.split('\n'):
                        ls = line.strip()
                        if ls.startswith('property description'):
                            # property description $$Name$$Description
                            desc_raw = ls.split('description', 1)[1].strip() if 'description' in ls else ''
                            if desc_raw:
                                # ZTE uses $$ separator: $$Name$$Description
                                parts = desc_raw.split('$$')
                                parts = [p.strip() for p in parts if p.strip()]
                                if len(parts) >= 2:
                                    onu['name'] = parts[0]
                                    onu['description'] = parts[1]
                                elif len(parts) == 1:
                                    onu['name'] = parts[0]
                        elif ls.startswith('name ') and not onu.get('name'):
                            # Fallback: 'name ONU-Name' line in running-config
                            onu['name'] = ls.split(' ', 1)[1].strip() if ' ' in ls else ''
                        elif ls.startswith('description ') and not onu.get('description'):
                            onu['description'] = ls.split(' ', 1)[1].strip() if ' ' in ls else ''
                        elif ls.startswith('service-port') and 'vlan' in ls:
                            # Extract VLAN for reference
                            vm = re.search(r'vlan\s+(\d+)', ls)
                            if vm and not onu.get('vlan'):
                                onu['vlan'] = int(vm.group(1))
            except Exception as e:
                logger.debug(f"epon running-config {iface}: {e}")

        # Step 3: Detect vendor from MAC OUI prefix
        for onu in epon_onus:
            if not onu.get('actual_type') and onu.get('serial_number'):
                mac = onu['serial_number']
                # Common OUI prefixes
                oui_map = {
                    '543E64': 'ZTE',
                    '002FD9': 'ZTE',
                    'EC6CB5': 'ZTE',
                    '001141': 'ZTE',
                    '00D48F': 'ZTE',
                    'B03055': 'ZTE',
                    '688B0F': 'ZTE',
                    '6CD2B2': 'ZTE',
                    '442295': 'ZTE',
                    '74B57E': 'ZTE',
                    '802278': 'ZTE',
                    '28BF89': 'ZTE',
                    '1C784E': 'ZTE',
                    'A09B12': 'ZTE',
                    'B05365': 'ZTE',
                    'FC8E5B': 'ZTE',
                    'B0B194': 'ZTE',
                    '6458AD': 'ZTE',
                }
                oui = mac[:6].upper()
                if oui in oui_map:
                    onu['actual_type'] = oui_map[oui]

        # Step 4: Collect RX/TX power for online EPON ONUs
        # ZTE C320 EPON supports 'show pon power attenuation epon-onu_X/Y/Z:N'
        # Same output format as GPON:
        #   up    Rx :-20.915(dbm)   Tx:1.279(dbm)    Attenuation:22.194(dB)
        #   down  Tx :7.547(dbm)     Rx:-15.590(dbm)  Attenuation:23.137(dB)
        for onu in epon_onus:
            if onu['status'] != 'online':
                continue
            iface = f"epon-onu_{onu['frame']}/{onu['slot']}/{onu['port']}:{onu['onu_id']}"
            try:
                pw_out = self._send_command(tn, f'show pon power attenuation {iface}', timeout=8)
                if pw_out and '%Error' not in pw_out and 'Invalid' not in pw_out:
                    for line in pw_out.split('\n'):
                        ls = line.strip()
                        ll = ls.lower()
                        if ll.startswith('up'):
                            rx_m = re.search(r'Rx\s*:\s*([-]?\d+\.?\d*)', ls)
                            tx_m = re.search(r'Tx\s*:\s*([-]?\d+\.?\d*)', ls)
                            if rx_m: onu['rx_power'] = float(rx_m.group(1))    # OLT RX upstream
                            if tx_m: onu['tx_power'] = float(tx_m.group(1))    # ONU TX upstream
                        elif ll.startswith('down'):
                            rx_m = re.search(r'Rx\s*:\s*([-]?\d+\.?\d*)', ls)
                            if rx_m: onu['onu_rx_power'] = float(rx_m.group(1))  # ONU RX downstream
            except Exception as e:
                logger.debug(f"epon power attenuation {iface}: {e}")

            # OLT RX: 'attenuation' returns "Rx :no signal" on some ONUs; C300 also has
            # 'show pon power olt-rx <iface>' (format: "<iface>  -20.1(dbm)").
            if onu.get('rx_power') is None:
                try:
                    o = self._send_command(tn, f'show pon power olt-rx {iface}', timeout=8)
                    if o and '%Error' not in o and 'Invalid' not in o:
                        m = re.search(r'epon-onu_\S+\s+(-?\d+\.?\d*)\s*\(dbm\)', o, re.I)
                        if m:
                            onu['rx_power'] = float(m.group(1))
                except Exception as e:
                    logger.debug(f"epon olt-rx {iface}: {e}")

            # Distance: 'show onu mpcpinfo' -> "RoundTripTime: 750 tq (1.226 km)"
            try:
                o = self._send_command(tn, f'show onu mpcpinfo {iface}', timeout=8)
                m = re.search(r'RoundTripTime:.*?\(([\d.]+)\s*km\)', o or '')
                if m:
                    onu['distance'] = int(round(float(m.group(1)) * 1000))
            except Exception as e:
                logger.debug(f"epon mpcpinfo {iface}: {e}")

        return epon_onus

    def _collect_epon_onus_fast(self, ip=None, username=None, password=None, port=None):
        """Lightweight EPON ONU collection — only 'show epon onu state', no running-config.
        Used by light sync to get EPON ONU status without slow per-ONU Telnet calls.
        Can be called standalone (creates own connection) or reuse existing."""
        epon_onus = []
        if ip:
            tc = TelnetCollector(ip, username, password, port)
        else:
            tc = self
        tn = tc._connect()
        if not tn:
            return epon_onus
        try:
            # C300 V2.1.0 rejects the global form; it needs the interface
            # (show epon onu state epon-olt_F/S/P). C320 accepts the global form.
            outputs = []
            card_out = tc._send_command(tn, 'show card')
            for line in card_out.split('\n'):
                p_ = line.split()
                if (len(p_) >= 6 and p_[0].isdigit() and p_[2].isdigit() and p_[3].upper().startswith('ETG')
                        and 'OFFLINE' not in line.upper()):
                    nports = int(p_[5]) if p_[5].isdigit() else 8
                    for pn in range(1, nports + 1):
                        o = tc._send_command(tn, f'show epon onu state epon-olt_{p_[0]}/{p_[2]}/{pn}', timeout=20)
                        if o and 'epon-onu_' in o:
                            outputs.append(o)
            if not outputs:
                outputs.append(tc._send_command(tn, 'show epon onu state', timeout=20))
            state_output = '\n'.join(outputs)
            for line in state_output.split('\n'):
                line = line.strip()
                if not line or line.startswith('---') or line.startswith('OnuIndex') or line.startswith('ONU Number'):
                    continue
                m = re.match(r'epon-onu_(\d+)/(\d+)/(\d+):(\d+)\s+(Power\s+Off|\S+)\s+(\S+)\s+(\S+)', line)
                if m:
                    frame = int(m.group(1))
                    slot = int(m.group(2))
                    port = int(m.group(3))
                    onu_id = int(m.group(4))
                    online_status = m.group(5).lower()
                    reg_mac = m.group(7)
                    if 'online' in online_status:
                        status = 'online'
                    elif 'power' in online_status or 'off' in online_status:
                        status = 'offline'
                    elif 'los' in online_status:
                        status = 'los'
                    elif 'dying' in online_status:
                        status = 'dyinggasp'
                    else:
                        status = 'offline'
                    mac_ok = re.fullmatch(r'[0-9a-fA-F]{4}\.[0-9a-fA-F]{4}\.[0-9a-fA-F]{4}', reg_mac or '')
                    mac_clean = reg_mac.replace('.', '').upper() if mac_ok and reg_mac != '0000.0000.0000' else ''
                    epon_onus.append({
                        'frame': frame, 'slot': slot, 'port': port,
                        'onu_id': onu_id,
                        'onu_index': compute_onu_index(frame, slot, port, onu_id),
                        'serial_number': mac_clean,
                        'name': '', 'description': '', 'pppoe': '',
                        'status': status, 'actual_type': '',
                        'rx_power': None, 'tx_power': None, 'distance': None,
                        'last_dereg_reason': '', 'oper_state': 0, 'reg_status': 0,
                        'card_type': 'epon',
                    })
            # Daya optik ONU online (1 perintah/ONU) — tanpa ini sync ringan
            # menimpa RX/TX EPON dengan kosong tiap 5 menit.
            for onu in epon_onus:
                if onu['status'] != 'online':
                    continue
                iface = f"epon-onu_{onu['frame']}/{onu['slot']}/{onu['port']}:{onu['onu_id']}"
                try:
                    pw = tc._send_command(tn, f'show pon power attenuation {iface}', timeout=8)
                    if pw and '%Error' not in pw and 'Invalid' not in pw:
                        for ln in pw.split('\n'):
                            ls = ln.strip()
                            ll = ls.lower()
                            rx_m = re.search(r'Rx\s*:\s*(-?\d+\.?\d*)', ls)
                            tx_m = re.search(r'Tx\s*:\s*(-?\d+\.?\d*)', ls)
                            if ll.startswith('up'):
                                if rx_m: onu['rx_power'] = float(rx_m.group(1))
                                if tx_m: onu['tx_power'] = float(tx_m.group(1))
                            elif ll.startswith('down') and rx_m:
                                onu['onu_rx_power'] = float(rx_m.group(1))
                except Exception as e:
                    logger.debug(f"epon fast power {iface}: {e}")
            tn.write('exit\n')
            tn.close()
        except Exception as e:
            logger.debug(f"_collect_epon_onus_fast: {e}")
            try: tn.close()
            except: pass
        return epon_onus

    def _parse_show_card(self, output):
        cards = []
        for line in output.split('\n'):
            line = line.strip()
            if not line or line.startswith('-') or line.startswith('Rack') or line.startswith('Slot'): continue
            parts = line.split()
            if len(parts) >= 4:
                try:
                    rack, shelf, slot = int(parts[0]), int(parts[1]), int(parts[2])
                    cfg_type = parts[3] if len(parts) > 3 else ''
                    real_type = ''
                    status = 'UNKNOWN'
                    port_count = 0
                    if len(parts) > 4 and parts[4].isalpha():
                        real_type = parts[4]
                        # parts[5] is port count
                        if len(parts) > 5 and parts[5].isdigit():
                            port_count = int(parts[5])
                        status = parts[-1].upper()
                    else:
                        if len(parts) > 5 and parts[5].isdigit():
                            port_count = int(parts[5])
                        status = parts[-1].upper()
                    cards.append({'slot': slot, 'rack': rack, 'shelf': shelf,
                                  'type': real_type if real_type else cfg_type,
                                  'cfg_type': cfg_type, 'real_type': real_type,
                                  'status': status, 'port_count': port_count})
                except (ValueError, IndexError): continue
        return cards

    def _parse_show_process(self, output):
        """Parse 'show process' — per-slot CPU% and memory usage.
        Row: rack shelf slot CPU(5s) CPU(1m) CPU(5m) PhyMem(MB) Memory"""
        stats = {}
        for line in output.split('\n'):
            parts = line.strip().split()
            if len(parts) < 8 or not parts[0].isdigit():
                continue
            try:
                stats[int(parts[2])] = {
                    'cpu': int(parts[4].rstrip('%')),   # CPU(1m) — stabil untuk display
                    'cpu5s': int(parts[3].rstrip('%')),
                    'cpu5m': int(parts[5].rstrip('%')),
                    'mem_mb': int(parts[6]),
                    'mem': int(parts[7].rstrip('%')),
                }
            except (ValueError, IndexError):
                continue
        return stats

    def _parse_show_fan(self, output):
        fans = []
        in_fan_table = False
        for line in output.split('\n'):
            line = line.strip()
            if 'FanUnitId' in line and 'ActualSpeed' in line:
                in_fan_table = True; continue
            if line.startswith('---') and in_fan_table: continue
            if in_fan_table and line:
                parts = line.split()
                if len(parts) >= 3:
                    try:
                        fan_num = int(parts[0])
                        speed_level = parts[1]
                        rpm = int(parts[2])
                        fans.append({'number': fan_num, 'status': 'online' if rpm > 0 else 'offline',
                                     'rpm': rpm, 'speed_level': f'Standard ({speed_level})'})
                    except (ValueError, IndexError): in_fan_table = False
                elif line and not line[0].isdigit(): in_fan_table = False
        return fans

    def configure_system(self, snmp_community_ro='', snmp_community_rw='',
                         admin_username='', admin_password='',
                         snmp_port=None):
        """Configure SNMP community strings and administrator user on the OLT via CLI.

        ZTE C320/C300 CLI commands:
          conf t
          snmp-server community <string> ro
          snmp-server community <string> rw
          no snmp-server community public   (remove default)
          username <name> password <pass> level 15
          end
          write

        Returns (success, message, output_log).
        """
        tn = self._connect()
        if not tn:
            return False, 'Telnet connection failed', ''

        output_lines = []
        try:
            # Enter config mode
            out = self._send_command(tn, 'configure terminal')
            output_lines.append(f'$ configure terminal\n{out}')

            # SNMP Community (Read-Only)
            if snmp_community_ro:
                # Remove old default community if setting a custom one
                if snmp_community_ro != 'public':
                    out = self._send_command(tn, 'no snmp-server community public')
                    output_lines.append(f'$ no snmp-server community public\n{out}')
                out = self._send_command(tn, f'snmp-server community {snmp_community_ro} ro')
                output_lines.append(f'$ snmp-server community {snmp_community_ro} ro\n{out}')

            # SNMP Community (Read-Write)
            if snmp_community_rw:
                out = self._send_command(tn, f'snmp-server community {snmp_community_rw} rw')
                output_lines.append(f'$ snmp-server community {snmp_community_rw} rw\n{out}')

            # SNMP port (ZTE uses default 161, usually not changed via CLI but via management VLAN)
            # Skip if not specified

            # Admin user
            if admin_username and admin_password:
                out = self._send_command(tn, f'username {admin_username} password {admin_password} level 15')
                output_lines.append(f'$ username {admin_username} password *** level 15\n{out}')

            # Exit config mode
            out = self._send_command(tn, 'end')
            output_lines.append(f'$ end\n{out}')

            # Save config
            out = self._send_command(tn, 'write')
            output_lines.append(f'$ write\n{out}')

            tn.close()

            full_log = '\n'.join(output_lines)
            # Check for errors in output
            has_error = any('% ' in line and 'Error' in line for line in output_lines)
            if has_error:
                return False, 'CLI returned errors — check log', full_log
            return True, 'System configuration applied successfully', full_log

        except Exception as e:
            logger.error(f"configure_system error: {e}")
            try: tn.close()
            except: pass
            return False, str(e), '\n'.join(output_lines)

    def get_fan_config(self):
        """Read `show fan` (C300). Returns (ok, dict_or_message)."""
        import fan_config
        tn = self._connect()
        if not tn:
            return False, 'Telnet connection failed'
        try:
            out = self._send_command(tn, 'show fan', timeout=15)
            tn.close()
            cfg = fan_config.parse_show_fan(out)
            if len(cfg['percents']) != 4 or len(cfg['temps']) != 4:
                return False, 'Format show fan tidak dikenali (bukan C300?)'
            return True, cfg
        except Exception as e:
            try: tn.close()
            except Exception: pass
            return False, str(e)

    def set_fan_config(self, percents, temps):
        """Apply fan speed percents + temperature thresholds (C300), verify, then `write`.

        Values must already be validated by fan_config.validate_fan_payload.
        Returns (ok, message, log, new_config).
        """
        import fan_config
        tn = self._connect()
        if not tn:
            return False, 'Telnet connection failed', '', None
        log = []
        try:
            out = self._send_command(tn, 'configure terminal'); log.append(f'$ configure terminal\n{out}')
            for cmd in fan_config.fan_commands(percents, temps):
                out = self._send_command(tn, cmd, timeout=15)
                log.append(f'$ {cmd}\n{out}')
                if '%Error' in out or '%Code' in out or 'Invalid' in out:
                    self._send_command(tn, 'end')
                    tn.close()
                    return False, 'OLT menolak perintah kipas — konfigurasi dihentikan', '\n'.join(log), None
            out = self._send_command(tn, 'end'); log.append(f'$ end\n{out}')
            chk = self._send_command(tn, 'show fan', timeout=15)
            new_cfg = fan_config.parse_show_fan(chk)
            if new_cfg['percents'] != list(percents) or new_cfg['temps'] != list(temps):
                tn.close()
                return False, 'Nilai di OLT tidak sama dengan yang diminta (tidak disimpan ke startup)', '\n'.join(log), new_cfg
            out = self._send_command(tn, 'write', timeout=30); log.append(f'$ write\n{out}')
            tn.close()
            return True, 'Pengaturan kipas diterapkan dan disimpan', '\n'.join(log), new_cfg
        except Exception as e:
            logger.error(f"set_fan_config error: {e}")
            try: tn.close()
            except Exception: pass
            return False, str(e), '\n'.join(log), None

    def show_snmp_config(self):
        """Fetch current SNMP community configuration from OLT via CLI.

        ZTE C320: 'show snmp community' shows lines like:
          snmp-server community public view AllView ro
          snmp-server community private view AllView
        (no ro/rw suffix = default read-only)
        Returns list of {community, access} where access is 'ro' or 'rw'.
        """
        tn = self._connect()
        if not tn:
            return [], 'Telnet connection failed'
        try:
            out = self._send_command_idle(tn, 'show running-config', max_timeout=30)
            tn.close()
            communities = []
            for line in out.split('\n'):
                line = line.strip()
                if 'snmp-server community' not in line.lower():
                    continue
                parts = line.split()
                # Format: snmp-server community <name> view <view> [ro|rw]
                try:
                    idx = [i for i, p in enumerate(parts) if p.lower() == 'community'][0]
                    community = parts[idx + 1] if idx + 1 < len(parts) else None
                    if not community:
                        continue
                    # Determine access: look for ro/rw at end of line
                    access = 'ro'  # default
                    last_token = parts[-1].lower()
                    if last_token == 'rw':
                        access = 'rw'
                    elif last_token == 'ro':
                        access = 'ro'
                    communities.append({'community': community, 'access': access})
                except (IndexError, ValueError):
                    continue
            # Deduplicate
            seen = set()
            result = []
            for c in communities:
                key = (c['community'], c['access'])
                if key not in seen:
                    seen.add(key)
                    result.append(c)
            return result, out
        except Exception as e:
            logger.error(f"show_snmp_config error: {e}")
            try: tn.close()
            except: pass
            return [], str(e)

    def add_snmp_community(self, community, access='ro'):
        """Add an SNMP community on the OLT.
        access: 'ro' (read-only) or 'rw' (read-write)
        Returns (success, message, cli_log).
        """
        tn = self._connect()
        if not tn:
            return False, 'Telnet connection failed', ''
        log_lines = []
        try:
            out = self._send_command(tn, 'configure terminal')
            log_lines.append(f'$ configure terminal\n{out}')
            out = self._send_command(tn, f'snmp-server community {community} {access}')
            log_lines.append(f'$ snmp-server community {community} {access}\n{out}')
            out = self._send_command(tn, 'end')
            log_lines.append(f'$ end\n{out}')
            out = self._send_command(tn, 'write')
            log_lines.append(f'$ write\n{out}')
            tn.close()
            full = '\n'.join(log_lines)
            if '% ' in full and 'Error' in full:
                return False, 'CLI error — check log', full
            return True, f'SNMP community "{community}" ({access}) added', full
        except Exception as e:
            try: tn.close()
            except: pass
            return False, str(e), '\n'.join(log_lines)

    def delete_snmp_community(self, community):
        """Delete an SNMP community from the OLT.
        Returns (success, message, cli_log).
        """
        tn = self._connect()
        if not tn:
            return False, 'Telnet connection failed', ''
        log_lines = []
        try:
            out = self._send_command(tn, 'configure terminal')
            log_lines.append(f'$ configure terminal\n{out}')
            out = self._send_command(tn, f'no snmp-server community {community}')
            log_lines.append(f'$ no snmp-server community {community}\n{out}')
            out = self._send_command(tn, 'end')
            log_lines.append(f'$ end\n{out}')
            out = self._send_command(tn, 'write')
            log_lines.append(f'$ write\n{out}')
            tn.close()
            full = '\n'.join(log_lines)
            if '% ' in full and 'Error' in full:
                return False, 'CLI error — check log', full
            return True, f'SNMP community "{community}" deleted', full
        except Exception as e:
            try: tn.close()
            except: pass
            return False, str(e), '\n'.join(log_lines)

    def show_users(self):
        """Fetch current CLI users from OLT.
        ZTE C320 'show username' output format:
          cli user global configuration
          -----------------------------------------------------------------------
          suspend mode: none

          name     sessions  pri  OperStatus  login-begin  login-end  expire-date
          status
          ---------------------------------------------------------------------------
          zte           16     1   Normal     00:00:00    23:59:59    2099-12-31 23:59:59
          Enable
          salfanet      16    15   Normal     00:00:00    23:59:59    2099-12-31 23:59:59
          Enable

        Each user spans two lines: data line + 'Enable' line.
        Fields: name, sessions, pri (privilege level), OperStatus, ...
        Returns list of {username, level}.
        """
        tn = self._connect()
        if not tn:
            return [], 'Telnet connection failed'
        try:
            out = self._send_command(tn, 'show username', timeout=10)
            tn.close()
            users = []
            lines = out.split('\n')
            # Find the separator line (---), then parse data lines after it
            data_start = False
            for line in lines:
                line = line.strip()
                if line.startswith('---') and len(line) > 10:
                    data_start = True
                    continue
                if not data_start:
                    continue
                # Skip empty lines, 'Enable' continuation lines, and 'status' header continuation
                if not line or line == 'Enable' or line == 'status':
                    continue
                # Skip lines that are clearly not user data
                if line.lower().startswith(('suspend', 'cli user', 'name ')):
                    continue
                parts = line.split()
                # User data line: name sessions pri OperStatus ...
                # Must have at least 4 fields and 2nd field (sessions) should be a number
                if len(parts) >= 4 and parts[1].isdigit():
                    username = parts[0]
                    level = parts[2]  # pri field
                    # Validate level is numeric
                    if not level.isdigit():
                        level = ''
                    users.append({'username': username, 'level': level})
            # Deduplicate
            seen = set()
            result = []
            for u in users:
                if u['username'] not in seen:
                    seen.add(u['username'])
                    result.append(u)
            return result, out
        except Exception as e:
            logger.error(f"show_users error: {e}")
            try: tn.close()
            except: pass
            return [], str(e)

    def add_user(self, username, password, level=15):
        """Add or update a CLI user on the OLT.
        Returns (success, message, cli_log).
        """
        tn = self._connect()
        if not tn:
            return False, 'Telnet connection failed', ''
        log_lines = []
        try:
            out = self._send_command(tn, 'configure terminal')
            log_lines.append(f'$ configure terminal\n{out}')
            out = self._send_command(tn, f'username {username} password {password} level {level}')
            log_lines.append(f'$ username {username} password *** level {level}\n{out}')
            out = self._send_command(tn, 'end')
            log_lines.append(f'$ end\n{out}')
            out = self._send_command(tn, 'write')
            log_lines.append(f'$ write\n{out}')
            tn.close()
            full = '\n'.join(log_lines)
            if '% ' in full and 'Error' in full:
                return False, 'CLI error — check log', full
            return True, f'User "{username}" saved (level {level})', full
        except Exception as e:
            try: tn.close()
            except: pass
            return False, str(e), '\n'.join(log_lines)

    def delete_user(self, username):
        """Delete a CLI user from the OLT.
        Returns (success, message, cli_log).
        """
        tn = self._connect()
        if not tn:
            return False, 'Telnet connection failed', ''
        log_lines = []
        try:
            out = self._send_command(tn, 'configure terminal')
            log_lines.append(f'$ configure terminal\n{out}')
            out = self._send_command(tn, f'no username {username}')
            log_lines.append(f'$ no username {username}\n{out}')
            out = self._send_command(tn, 'end')
            log_lines.append(f'$ end\n{out}')
            out = self._send_command(tn, 'write')
            log_lines.append(f'$ write\n{out}')
            tn.close()
            full = '\n'.join(log_lines)
            if '% ' in full and 'Error' in full:
                return False, 'CLI error — check log', full
            return True, f'User "{username}" deleted', full
        except Exception as e:
            try: tn.close()
            except: pass
            return False, str(e), '\n'.join(log_lines)
