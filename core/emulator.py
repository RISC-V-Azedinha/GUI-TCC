# core/emulator.py
import re
from typing import Tuple, Dict, List
import struct

class RISCV_Emulator:
    """
    Model (MVC): Responsável puramente pela lógica de negócio e simulação do hardware.
    """
    ARCHS = ("multi", "pipeline")
    STAGES = ("IF", "ID", "EX", "MEM", "WB")
    WRITERS = ("li", "mv", "add", "addi", "lui", "lw")

    def __init__(self, arch: str = "multi") -> None:
        # Microarquitetura emulada: "multi" (a máquina de estados do multiciclo, um estágio por clock) ou
        # "pipeline" (os 5 estágios ao mesmo tempo, com encaminhamento, bolha no load-use e previsão BTFN,
        # como o núcleo rtl/core/pipeline do SoC)
        self.arch: str = arch if arch in self.ARCHS else "multi"
        self.regs: List[int] = [0] * 32
        self.memory: Dict[int, int] = {}
        self.pc: int = 0
        self.stage: int = 0
        self.exec_pc: int = 0  # PC da instrução em execução (capturado no IF)

        self.IR: str = ""
        self.op: str = ""
        self.rd: int = 0
        self.rs1: int = 0
        self.rs2: int = 0
        self.imm: int = 0
        self.A: int = 0
        self.B: int = 0
        self.ALUOut: int = 0
        self.MDR: int = 0
        
        self.labels: Dict[str, int] = {}
        self.instructions: List[str] = []
        self.line_map: Dict[int, int] = {} 
        self.halted: bool = False

        # Contadores (os dois núcleos): ciclos de clock e instruções concluídas
        self.cycles: int = 0
        self.retired: int = 0

        # Estado do pipeline: o conteúdo de cada estágio no último ciclo (None = bolha) e as decisões tomadas
        # nele, que valem no ciclo seguinte
        self.pipe: List = [None] * 5
        self._stall: bool = False      # load-use: IF e ID seguram, EX recebe uma bolha
        self._squash: int = 0          # quantos estágios mais novos (IF, depois ID) viram bolha
        self._fetch_on: bool = True    # o wfi em ID para a busca
        
        self.abi: Dict[str, int] = {
            'zero':0, 'ra':1, 'sp':2, 'gp':3, 'tp':4, 't0':5, 't1':6, 't2':7,
            's0':8, 'fp':8, 's1':9, 'a0':10, 'a1':11, 'a2':12, 'a3':13, 'a4':14,
            'a5':15, 'a6':16, 'a7':17, 's2':18, 's3':19, 's4':20, 's5':21,
            's6':22, 's7':23, 's8':24, 's9':25, 's10':26, 's11':27, 't3':28,
            't4':29, 't5':30, 't6':31
        }

    def get_reg_idx(self, name: str) -> int:
        name = name.strip().replace(',', '')
        if name in self.abi: return self.abi[name]
        if name.startswith('x') and name[1:].isdigit(): return int(name[1:])
        return 0

    def parse_mem_op(self, op_str: str) -> Tuple[int, int]:
        match = re.match(r"(-?(?:0x[0-9a-fA-F]+|\d+))\((.*?)\)", op_str)
        if match:
            return int(match.group(1), 0), self.get_reg_idx(match.group(2))
        return 0, 0

    def set_arch(self, arch: str) -> None:
        """Troca a microarquitetura emulada (o chamador refaz o parse_code para recomeçar)."""
        self.arch = arch if arch in self.ARCHS else "multi"

    def parse_code(self, text: str) -> None:
        self.__init__(self.arch)
        
        lines = text.split('\n')
        for line_idx, line in enumerate(lines):
            raw = line.split('#')[0].strip()
            if not raw or raw.startswith('.'): continue
            
            if ':' in raw:
                parts = raw.split(':')
                label = parts[0].strip()
                self.labels[label] = len(self.instructions)
                inst = parts[1].strip()
                if inst:
                    self.line_map[len(self.instructions)] = line_idx
                    self.instructions.append(inst)
            else:
                self.line_map[len(self.instructions)] = line_idx
                self.instructions.append(raw)

    def get_current_line(self) -> int:
        return self.line_map.get(self.pc, -1)

    def get_exec_line(self) -> int:
        """Linha da instrução que está percorrendo os estágios (não o próximo PC)."""
        return self.line_map.get(self.exec_pc, -1)

    def clock_tick(self) -> Tuple[bool, str, int]:
        if self.arch == "pipeline":
            return self._tick_pipeline()
        if self.halted: return False, "", -1
        self.cycles += 1

        current_stage = self.stage
        msg = ""

        if self.stage == 0: # IF
            self.exec_pc = self.pc
            if self.pc >= len(self.instructions):
                self.halted = True
                return False, "Fim da execução (EOF).", current_stage
            self.IR = self.instructions[self.pc]
            msg = f"[ IF  ] Buscou instrução em PC={self.pc}: '{self.IR}'"
            self.stage = 1
            
        elif self.stage == 1: # ID
            msg = self.stage_decode()
            self.stage = 2
            
        elif self.stage == 2: # EX
            msg = self.stage_execute()
            # Máquina de estados ajustada para as novas instruções
            if self.op in ['lw', 'sw']:
                self.stage = 3 
            elif self.op in ['li', 'mv', 'add', 'addi', 'lui']:
                self.stage = 4 
            elif self.op in ['j', 'beq', 'bne']:
                self.stage = 0 
            elif self.op == 'wfi':
                self.stage = 4 
            else:
                self.stage = 0
            
        elif self.stage == 3: # MEM
            msg = self.stage_memory()
            if self.op == 'lw':
                self.stage = 4 
            else:
                self.stage = 0 
            
        elif self.stage == 4: # WB
            msg = self.stage_writeback()
            self.stage = 0 

        if self.stage == 0 and current_stage != 0:
            self.retired += 1
        return True, msg, current_stage

    def stage_decode(self) -> str:
        parts = self.IR.replace(',', ' ').split()
        self.op = parts[0].lower() # .lower() para evitar problemas com maiúsculas
        self.rd = self.rs1 = self.rs2 = self.imm = self.A = self.B = 0
        
        try:
            if self.op == 'lui':
                self.rd = self.get_reg_idx(parts[1])
                # Lui carrega o valor e desloca 12 bits para a esquerda (Upper Immediate)
                self.imm = int(parts[2], 0) << 12
                return f"[ ID  ] Decodificado 'lui': Alvo x{self.rd}, Imediato deslocado={hex(self.imm)}"
            
            elif self.op == 'li':
                self.rd = self.get_reg_idx(parts[1])
                self.imm = int(parts[2], 0)
                return f"[ ID  ] Decodificado 'li': Alvo x{self.rd}, Imediato={self.imm}"
            
            elif self.op == 'mv':
                self.rd = self.get_reg_idx(parts[1])
                self.rs1 = self.get_reg_idx(parts[2])
                self.A = self.regs[self.rs1]
                return f"[ ID  ] Decodificado 'mv': Lê x{self.rs1} (Valor={self.A})"
            
            elif self.op == 'add':
                self.rd = self.get_reg_idx(parts[1])
                self.rs1 = self.get_reg_idx(parts[2])
                self.rs2 = self.get_reg_idx(parts[3])
                self.A, self.B = self.regs[self.rs1], self.regs[self.rs2]
                return f"[ ID  ] Decodificado 'add': Lê x{self.rs1}({self.A}) e x{self.rs2}({self.B})"
            
            elif self.op == 'addi':
                self.rd = self.get_reg_idx(parts[1])
                self.rs1 = self.get_reg_idx(parts[2])
                self.imm = int(parts[3], 0)
                self.A = self.regs[self.rs1]
                return f"[ ID  ] Decodificado 'addi': Lê x{self.rs1}({self.A}), Imm={self.imm}"
            
            elif self.op == 'lw':
                self.rd = self.get_reg_idx(parts[1])
                self.imm, self.rs1 = self.parse_mem_op(parts[2])
                self.A = self.regs[self.rs1]
                return f"[ ID  ] Decodificado 'lw': Base x{self.rs1}({self.A}), Offset={self.imm}"
            
            elif self.op == 'sw':
                self.rs2 = self.get_reg_idx(parts[1])
                self.imm, self.rs1 = self.parse_mem_op(parts[2])
                self.A, self.B = self.regs[self.rs1], self.regs[self.rs2]
                return f"[ ID  ] Decodificado 'sw': Salvar x{self.rs2}({self.B}) em Base x{self.rs1}({self.A})+{self.imm}"
            
            elif self.op == 'j':
                self.imm = self.labels.get(parts[1], self.pc + 1)
                return f"[ ID  ] Decodificado 'j': Alvo '{parts[1]}' resolvido para PC={self.imm}"
            
            elif self.op in ['beq', 'bne']:
                self.rs1, self.rs2 = self.get_reg_idx(parts[1]), self.get_reg_idx(parts[2])
                self.A, self.B = self.regs[self.rs1], self.regs[self.rs2]
                self.imm = self.labels.get(parts[3], self.pc + 1)
                return f"[ ID  ] Decodificado '{self.op}': Lê x{self.rs1}({self.A}) e x{self.rs2}({self.B})"
            
            elif self.op == 'wfi':
                return "[ ID  ] Decodificado 'wfi': Aguardar Interrupção (Halt)"
            
            else:
                return f"[ ID  ] Opcode ignorado/desconhecido: {self.op}"
        except Exception:
            return "[ ID  ] Erro ao decodificar operandos."

    def stage_execute(self) -> str:
        if self.op == 'lui':
            self.ALUOut = self.imm
            return f"[ EX  ] LUI Pass-through: Resultado = {hex(self.ALUOut)}"
        
        elif self.op in ['li', 'mv']:
            self.ALUOut = self.imm if self.op == 'li' else self.A
            return f"[ EX  ] ULA Pass-through: Resultado = {self.ALUOut}"
        
        elif self.op == 'add':
            self.ALUOut = self.A + self.B
            return f"[ EX  ] ULA: {self.A} + {self.B} = {self.ALUOut}"
        
        elif self.op == 'addi':
            self.ALUOut = self.A + self.imm
            return f"[ EX  ] ULA: {self.A} + {self.imm} = {self.ALUOut}"
        
        elif self.op in ['lw', 'sw']:
            self.ALUOut = (self.A + self.imm) & ~3
            return f"[ EX  ] Calcula Endereço: {self.A} + {self.imm} -> {self.ALUOut}"
        
        elif self.op == 'j':
            self.pc = self.imm
            return f"[ EX  ] Resolve Jump: Novo PC = {self.pc}"
        
        elif self.op == 'beq':
            self.pc = self.imm if self.A == self.B else self.pc + 1
            return f"[ EX  ] Resolve BEQ: {self.A} == {self.B} -> PC={self.pc}"
            
        elif self.op == 'bne':
            self.pc = self.imm if self.A != self.B else self.pc + 1
            return f"[ EX  ] Resolve BNE: {self.A} != {self.B} -> PC={self.pc}"
        
        else:
            return "[ EX  ] Nenhum cálculo necessário (NOP)."

    def stage_memory(self) -> str:
        if self.op == 'lw':
            if self.ALUOut not in self.memory: self.memory[self.ALUOut] = 0
            self.MDR = self.memory[self.ALUOut]
            return f"[ MEM ] Leu Memória: Mem[{self.ALUOut}] = {self.MDR}"
        elif self.op == 'sw':
            self.memory[self.ALUOut] = self.B
            self.pc += 1
            return f"[ MEM ] Escreveu Memória: Mem[{self.ALUOut}] <- {self.B}. PC Avançou"
        else:
            return "[ MEM ] Sem acesso à memória neste ciclo."

    def stage_writeback(self) -> str:
        if self.op in ['li', 'mv', 'add', 'addi', 'lui']:
            if self.rd != 0: self.regs[self.rd] = self.ALUOut
            self.pc += 1
            return f"[ WB  ] Registrador x{self.rd} atualizado para {self.ALUOut}. PC Avança."
        elif self.op == 'lw':
            if self.rd != 0: self.regs[self.rd] = self.MDR
            self.pc += 1
            return f"[ WB  ] Registrador x{self.rd} atualizado para {self.MDR}. PC Avança."
        elif self.op == 'wfi':
            self.halted = True
            return "[ WB  ] Halt acionado. Clock Paralisado."
        else:
            self.pc += 1
            return "[ WB  ] Ciclo concluído. PC Avança."

    # ==========================================================================================================
    # PIPELINE DE 5 ESTÁGIOS
    # ==========================================================================================================
    #
    # O mesmo comportamento do núcleo rtl/core/pipeline do SoC, no nível das instruções:
    #   - uma instrução entra por ciclo, e cada estágio trabalha numa instrução diferente;
    #   - encaminhamento EX/MEM -> EX e MEM/WB -> EX: a dependência de uma instrução da ULA não custa ciclos;
    #   - load-use: a instrução que usa o resultado de um lw logo em seguida espera um ciclo (bolha em EX);
    #   - j e desvios para trás (previstos tomados, BTFN) redirecionam a busca em ID: 1 ciclo perdido;
    #   - desvios são decididos em EX; previsão errada descarta as 2 instruções buscadas no caminho errado.
    # A busca é mostrada em um ciclo (no núcleo, a fila de busca esconde o segundo ciclo da BRAM).

    def _decode(self, idx: int) -> dict:
        """Decodifica a instrução idx num registro de pipeline (sem ler registradores: isso fica para o EX)."""
        text = self.instructions[idx]
        parts = text.replace(',', ' ').split()
        op = parts[0].lower()
        d = {"idx": idx, "text": text, "op": op, "rd": 0, "rs1": 0, "rs2": 0, "imm": 0, "target": idx + 1,
             "pred": False, "result": 0, "addr": 0, "store": 0}
        try:
            if op == 'lui':
                d["rd"], d["imm"] = self.get_reg_idx(parts[1]), int(parts[2], 0) << 12
            elif op == 'li':
                d["rd"], d["imm"] = self.get_reg_idx(parts[1]), int(parts[2], 0)
            elif op == 'mv':
                d["rd"], d["rs1"] = self.get_reg_idx(parts[1]), self.get_reg_idx(parts[2])
            elif op == 'add':
                d["rd"], d["rs1"], d["rs2"] = (self.get_reg_idx(parts[1]), self.get_reg_idx(parts[2]),
                                               self.get_reg_idx(parts[3]))
            elif op == 'addi':
                d["rd"], d["rs1"], d["imm"] = (self.get_reg_idx(parts[1]), self.get_reg_idx(parts[2]),
                                               int(parts[3], 0))
            elif op == 'lw':
                d["rd"] = self.get_reg_idx(parts[1])
                d["imm"], d["rs1"] = self.parse_mem_op(parts[2])
            elif op == 'sw':
                d["rs2"] = self.get_reg_idx(parts[1])
                d["imm"], d["rs1"] = self.parse_mem_op(parts[2])
            elif op == 'j':
                d["target"] = self.labels.get(parts[1], idx + 1)
            elif op in ('beq', 'bne'):
                d["rs1"], d["rs2"] = self.get_reg_idx(parts[1]), self.get_reg_idx(parts[2])
                d["target"] = self.labels.get(parts[3], idx + 1)
        except Exception:
            d["op"] = "nop"
        if op not in self.WRITERS:
            d["rd"] = 0
        return d

    def _reads(self, d: dict) -> Tuple[int, ...]:
        """Registradores que a instrução lê."""
        if d["op"] in ('mv', 'addi', 'lw'):
            return (d["rs1"],)
        if d["op"] in ('add', 'sw', 'beq', 'bne'):
            return (d["rs1"], d["rs2"])
        return ()

    def pipeline_view(self) -> List[Tuple[str, int]]:
        """O que está em cada estágio no último ciclo: (instrução ou '', linha do editor ou -1)."""
        out = []
        for d in self.pipe:
            if d is None:
                out.append(("", -1))
            else:
                out.append((d["text"], self.line_map.get(d["idx"], -1)))
        return out

    def _tick_pipeline(self) -> Tuple[bool, str, int]:
        if self.halted:
            return False, "", -1
        prev = list(self.pipe)
        ev: List[str] = []

        # 1. Conteúdo deste ciclo, a partir do anterior e das decisões tomadas nele
        for i in range(self._squash):
            prev[i] = None
        self._squash = 0
        if self._stall:
            cur = [prev[0], prev[1], None, prev[2], prev[3]]
            self._stall = False
        else:
            fetched = None
            if self._fetch_on and self.pc < len(self.instructions):
                fetched = self._decode(self.pc)
                self.pc += 1
            cur = [fetched, prev[0], prev[1], prev[2], prev[3]]
        self.pipe = cur

        if all(d is None for d in cur):
            self.halted = True
            cpi = self.cycles / self.retired if self.retired else 0
            return False, (f"Pipeline vazio: fim da execução. {self.retired} instruções em {self.cycles} ciclos "
                           f"(CPI {cpi:.2f})."), -1
        self.cycles += 1
        f_id, f_ex, f_mem, f_wb = cur[1], cur[2], cur[3], cur[4]

        # 2. WB: escreve o banco (na primeira metade do ciclo: o ID do mesmo ciclo já lê o valor novo)
        if f_wb is not None:
            self.retired += 1
            if f_wb["rd"] != 0:
                self.regs[f_wb["rd"]] = f_wb["result"]
                ev.append(f"WB: x{f_wb['rd']} = {f_wb['result']}")
            if f_wb["op"] == 'wfi':
                self.halted = True
                ev.append("WB: wfi concluído, núcleo parado")

        # 3. MEM: acesso à memória de dados
        if f_mem is not None:
            if f_mem["op"] == 'lw':
                f_mem["result"] = self.memory.setdefault(f_mem["addr"], 0)
                ev.append(f"MEM: lê Mem[{f_mem['addr']}] = {f_mem['result']}")
            elif f_mem["op"] == 'sw':
                self.memory[f_mem["addr"]] = f_mem["store"]
                ev.append(f"MEM: Mem[{f_mem['addr']}] <- {f_mem['store']}")

        # 4. EX: operandos pelo encaminhamento, ULA e decisão dos desvios
        if f_ex is not None:
            def operando(r: int) -> int:
                if r == 0:
                    return 0
                if f_mem is not None and f_mem["rd"] == r:
                    ev.append(f"encaminhamento EX/MEM -> EX: x{r} = {f_mem['result']} (de '{f_mem['text']}')")
                    return f_mem["result"]
                if f_wb is not None and f_wb["rd"] == r:
                    ev.append(f"encaminhamento MEM/WB -> EX: x{r} = {f_wb['result']} (de '{f_wb['text']}')")
                    return f_wb["result"]
                return self.regs[r]
            op = f_ex["op"]
            le = self._reads(f_ex)
            a = operando(f_ex["rs1"]) if len(le) >= 1 else 0
            b = operando(f_ex["rs2"]) if len(le) == 2 else 0
            if op in ('lui', 'li'):
                f_ex["result"] = f_ex["imm"]
            elif op == 'mv':
                f_ex["result"] = a
            elif op == 'add':
                f_ex["result"] = a + b
            elif op == 'addi':
                f_ex["result"] = a + f_ex["imm"]
            elif op in ('lw', 'sw'):
                f_ex["addr"] = (a + f_ex["imm"]) & ~3
                f_ex["store"] = b
            elif op in ('beq', 'bne'):
                taken = (a == b) if op == 'beq' else (a != b)
                if taken != f_ex["pred"]:
                    self.pc = f_ex["target"] if taken else f_ex["idx"] + 1
                    self._squash = 2
                    self._fetch_on = True
                    ev.append(f"EX: '{f_ex['text']}' {'tomado' if taken else 'não tomado'}, previsão errada: "
                              "descarta as 2 instruções de trás (2 ciclos perdidos)")
                else:
                    ev.append(f"EX: '{f_ex['text']}' {'tomado' if taken else 'não tomado'}, previsão certa")

        # 5. ID: detecção do load-use e redirecionamento do j e dos desvios para trás
        if f_id is not None and self._squash == 0:
            if (f_ex is not None and f_ex["op"] == 'lw' and f_ex["rd"] != 0
                    and f_ex["rd"] in self._reads(f_id)):
                self._stall = True
                ev.append(f"load-use: '{f_id['text']}' precisa de x{f_ex['rd']} do lw; espera 1 ciclo "
                          "(bolha em EX)")
            elif f_id["op"] == 'j':
                self.pc, self._squash = f_id["target"], 1
                ev.append(f"ID: j redireciona a busca para a instrução {f_id['target']} (1 ciclo perdido)")
            elif f_id["op"] in ('beq', 'bne') and f_id["target"] <= f_id["idx"]:
                f_id["pred"] = True
                self.pc, self._squash = f_id["target"], 1
                ev.append(f"ID: desvio para trás, previsto tomado (BTFN): busca no alvo (1 ciclo perdido)")
            elif f_id["op"] == 'wfi':
                self._fetch_on, self._squash = False, 1
                ev.append("ID: wfi, a busca para")

        nomes = []
        for nome, d in zip(self.STAGES, cur):
            nomes.append(f"{nome} {d['text'] if d else '—'}")
        msg = f"[C{self.cycles:>3}] " + "  |  ".join(nomes)
        if ev:
            msg += "<br>" + "<br>".join("&nbsp;&nbsp;&nbsp;&nbsp;↳ " + e for e in ev)
        if self.halted:
            cpi = self.cycles / self.retired if self.retired else 0
            msg += (f"<br>&nbsp;&nbsp;&nbsp;&nbsp;Fim: {self.retired} instruções em {self.cycles} ciclos "
                    f"(CPI {cpi:.2f}).")
        return True, msg, -1

    # --- MÉTODOS DE PAYLOAD (MANTIDOS) ---
    def get_binary_image(self, instructions_list):
        import struct
        payload = b''
        for instr in instructions_list:
            try:
                val = instr if isinstance(instr, int) else int(str(instr), 0)
                payload += struct.pack('<I', val & 0xFFFFFFFF)
            except:
                return b''
        return payload