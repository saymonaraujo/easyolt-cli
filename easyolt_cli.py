import typer
from rich.console import Console
from rich.table import Table
from typing import Optional, List, Dict
import requests
import paramiko
import time
import re
from jinja2 import Template
import os

app = typer.Typer()
console = Console()

EASYOLT_BACKEND_URL = os.environ.get("EASYOLT_BACKEND_URL", "http://localhost:8000")

BRIDGE_TEMPLATE = """# Autorização da ONU
cd onu
set whitelist phy_addr address {{ serial_number }} password null action add slot {{ slot }} pon {{ pon }} onu {{ posicao }} type {{ modelo }}

# Configuração Bridge na LAN1
cd lan
set epon slot {{ slot }} pon {{ pon }} onu {{ posicao }} port 1 service number 1
set epon slot {{ slot }} pon {{ pon }} onu {{ posicao }} port 1 service 1 vlan_mode tag 0 33024 {{ vlan }}
apply onu {{ slot }} {{ pon }} {{ posicao }} vlan"""

def get_olts() -> List[Dict]:
    try:
        response = requests.get(f"{EASYOLT_BACKEND_URL}/olts", timeout=10)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        console.print(f"[red]Error fetching OLTs from backend: {e}[/red]")
        raise typer.Exit(code=1)

class OltSSHClient:
    def __init__(self, olt: Dict):
        self.olt = olt
        self.ssh = paramiko.SSHClient()
        self.ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.shell = None

    def connect(self):
        try:
            self.ssh.connect(
                self.olt["ip"], 
                port=self.olt.get("port", 22), 
                username=self.olt["username"], 
                password=self.olt["password"], 
                timeout=15
            )
            self.shell = self.ssh.invoke_shell()
            time.sleep(2)
            if self.shell.recv_ready():
                self.shell.recv(99999)
        except Exception as e:
            console.print(f"[red]Failed to connect to OLT {self.olt['name']} ({self.olt['ip']}): {e}[/red]")
            return False
        return True

    def execute(self, commands: List[str]) -> str:
        if not self.shell:
            return ""
        output_acc = ""
        for cmd in commands:
            cmd = cmd.strip()
            if not cmd:
                continue
            self.shell.send(f"{cmd}\n")
            time.sleep(1)
            output = ""
            while self.shell.recv_ready():
                output += self.shell.recv(99999).decode('utf-8', errors='ignore')
                time.sleep(0.5)
            output_acc += output
        
        try:
            self.shell.send("cd /\n")
            time.sleep(1)
            while self.shell.recv_ready():
                self.shell.recv(99999)
        except:
            pass
        return output_acc

    def close(self):
        if self.ssh:
            self.ssh.close()

def parse_discovery_output(output: str) -> List[Dict]:
    onus = []
    current_slot = None
    current_pon = None
    
    for line in output.splitlines():
        header_match = re.search(r'SLOT\s*=\s*(\d+),\s*PON\s*=\s*(\d+)', line)
        if header_match:
            current_slot = int(header_match.group(1))
            current_pon = int(header_match.group(2))
            continue
        
        row_match = re.match(r'^\s*\d+\s+([\w\-]+)\s+(\w+)', line)
        if row_match and current_slot is not None and current_pon is not None:
            onu_type = row_match.group(1)
            phyid = row_match.group(2)
            onus.append({
                "phyid": phyid,
                "slot": current_slot,
                "pon": current_pon,
                "onu_type": onu_type
            })
    return onus

def get_next_position(ssh_client: OltSSHClient, slot: int, pon: int) -> int:
    output = ssh_client.execute(["cd onu", f"show authorization slot {slot} pon {pon}"])
    used_onus = set()
    for line in output.splitlines():
        line = line.strip()
        match = re.match(r'^(\d+)\s+(\d+)\s+(\d+)\s+', line)
        if match:
            s = int(match.group(1))
            p = int(match.group(2))
            onu = int(match.group(3))
            if s == slot and p == pon:
                used_onus.add(onu)
                
    for i in range(1, 129):
        if i not in used_onus:
            return i
    return -1

@app.command("list-olts")
def list_olts():
    """Lista as OLTs cadastradas no backend."""
    olts = get_olts()
    table = Table(title="Lista de OLTs")
    table.add_column("ID", justify="right", style="cyan", no_wrap=True)
    table.add_column("Nome", style="magenta")
    table.add_column("IP", style="green")
    table.add_column("Porta", style="green")

    for olt in olts:
        table.add_row(str(olt.get("id")), olt.get("name"), olt.get("ip"), str(olt.get("port")))
    
    console.print(table)

@app.command("list-unauth")
def list_unauth():
    """Lista as ONUs não provisionadas em todas as OLTs."""
    olts = get_olts()
    table = Table(title="ONUs Não Provisionadas (Unauth)")
    table.add_column("OLT", style="magenta")
    table.add_column("Slot", justify="right", style="cyan")
    table.add_column("PON", justify="right", style="cyan")
    table.add_column("PhyID", style="green")
    table.add_column("Tipo", style="yellow")

    with console.status("[bold green]Buscando ONUs não provisionadas nas OLTs...") as status:
        for olt in olts:
            client = OltSSHClient(olt)
            if client.connect():
                output = client.execute(["cd onu", "show discovery slot all pon all"])
                client.close()
                onus = parse_discovery_output(output)
                for onu in onus:
                    table.add_row(olt["name"], str(onu["slot"]), str(onu["pon"]), onu["phyid"], onu["onu_type"])
    
    console.print(table)

@app.command("provision-list")
def provision_list():
    """Lista as ONUs que seriam provisionadas."""
    olts = get_olts()
    table = Table(title="Projeção de Provisionamento de ONUs")
    table.add_column("OLT", style="magenta")
    table.add_column("Slot", justify="right", style="cyan")
    table.add_column("PON", justify="right", style="cyan")
    table.add_column("ONU No.", justify="right", style="red")
    table.add_column("PhyID", style="green")
    table.add_column("Tipo", style="yellow")

    with console.status("[bold green]Calculando posições de provisionamento...") as status:
        for olt in olts:
            client = OltSSHClient(olt)
            if client.connect():
                output = client.execute(["cd onu", "show discovery slot all pon all"])
                onus = parse_discovery_output(output)
                
                # Cache next positions per slot/pon
                next_pos_cache = {}
                for onu in onus:
                    slot, pon = onu["slot"], onu["pon"]
                    if (slot, pon) not in next_pos_cache:
                        next_pos_cache[(slot, pon)] = get_next_position(client, slot, pon)
                    
                    pos = next_pos_cache[(slot, pon)]
                    if pos != -1:
                        table.add_row(olt["name"], str(slot), str(pon), str(pos), onu["phyid"], onu["onu_type"])
                        next_pos_cache[(slot, pon)] += 1
                
                client.close()
    console.print(table)

@app.command("provision-all")
def provision_all(dry_run: bool = typer.Option(False, "--dry-run", help="Apenas imprime a renderização do jinja template sem executar na OLT")):
    """Provisiona todas as ONUs não provisionadas nas OLTs."""
    olts = get_olts()
    template = Template(BRIDGE_TEMPLATE)

    with console.status("[bold green]Processando provisionamento de todas as ONUs...") as status:
        for olt in olts:
            client = OltSSHClient(olt)
            if client.connect():
                output = client.execute(["cd onu", "show discovery slot all pon all"])
                onus = parse_discovery_output(output)
                
                next_pos_cache = {}
                for onu in onus:
                    slot, pon = onu["slot"], onu["pon"]
                    if (slot, pon) not in next_pos_cache:
                        next_pos_cache[(slot, pon)] = get_next_position(client, slot, pon)
                    
                    pos = next_pos_cache[(slot, pon)]
                    if pos == -1:
                        console.print(f"[red]Não há posição disponível na OLT {olt['name']} Slot {slot} PON {pon}[/red]")
                        continue
                    
                    vlan = slot * 1000 + pon
                    rendered = template.render(
                        serial_number=onu["phyid"],
                        slot=slot,
                        pon=pon,
                        posicao=pos,
                        modelo=onu["onu_type"],
                        vlan=vlan
                    )
                    
                    console.print(f"\n[bold blue]--- Provisão OLT: {olt['name']} | ONU: {onu['phyid']} | Pos: {pos} ---[/bold blue]")
                    if dry_run:
                        console.print("[yellow][DRY RUN] Comandos que seriam executados:[/yellow]")
                        console.print(rendered)
                    else:
                        console.print("[green]Executando comandos na OLT...[/green]")
                        commands = [cmd for cmd in rendered.splitlines() if cmd.strip() and not cmd.startswith("#")]
                        res = client.execute(commands)
                        console.print("[green]Comandos executados.[/green]")
                        
                    next_pos_cache[(slot, pon)] += 1

                client.close()

if __name__ == "__main__":
    app()
