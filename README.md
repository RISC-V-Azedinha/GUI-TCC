# GUI-TCC — Plataforma Didática RISC-V

Aplicação desktop (PyQt5) para ensino de Arquitetura de Computadores e Sistemas Embarcados, combinando **simulação de software** e **execução em hardware real** (FPGA) sobre um SoC RISC-V.

Cada aba da interface é um experimento independente, cobrindo desde o datapath de um processador multiciclo ou em pipeline até a inferência de uma rede neural acelerada por uma NPU dedicada:

| Aba | Módulo | Foco |
|---|---|---|
| **RV32I** | `ui/tabs/rv32i_widget.py` | Datapath multiciclo ou pipeline de 5 estágios (IF/ID/EX/MEM/WB), registradores, breakpoints |
| **I/O** | `ui/tabs/io_widget.py` | GPIO/UART mapeados em memória, compilação C → FPGA |
| **DMA** | `ui/tabs/dma_widget.py` | Arbitragem de barramento, Burst/Cycle Stealing/Round-Robin/Weighted |
| **OS Console** | `ui/tabs/os_console_widget.py` | Multitarefa preemptiva (CLINT/PLIC), heap e desfragmentação |
| **NPU** | `ui/tabs/npu_widget.py` | Systolic Array 3x3, pipeline de pós-processamento (PPU) |
| **Tiling** | `ui/tabs/tiling_widget.py` | Multiplicação de matrizes em blocos sobre hardware pequeno |
| **Neural Network** | `ui/tabs/nn_widget.py` | Inferência MNIST na NPU (PyTorch + hardware) |

## Estrutura do projeto

```
GUI-TCC/
├── main.py              # Ponto de entrada da aplicação
├── ui/                   # Widgets e estilos da interface (PyQt5)
│   └── tabs/             # Um widget por experimento/aba
├── core/                 # Modelos e lógica de simulação (emulador, NPU, drivers seriais)
├── controllers/          # Camada de controle (MVC) entre UI e core
├── artifacts/            # Binários e firmware (kernel, bootloader, pesos treinados)
├── build/                # Artefatos de build gerados para a FPGA
├── docs/                 # Roteiro de experimentos (LaTeX) — ver seção abaixo
└── GUI-TCC.spec          # Receita do PyInstaller para o executável Windows
```

## Download (Windows)

A versão pronta para Windows está na página de [Releases](https://github.com/RISC-V-Azedinha/GUI-TCC/releases): baixe o `GUI-TCC-windows-x64.zip`, extraia e execute `GUI-TCC.exe` (não é preciso instalar Python).

> ⚠️ Os binários deste repositório (`artifacts/cnn_server.bin`, `artifacts/kernel.bin`) e os endereços do laboratório de I/O seguem o mapa de memória do SoC RISC-V **v3.0 ou posterior** (GPIO em `0x1000_2000`, VGA em `0x2000_0000`, NPU em `0x2002_0000`). Grave na FPGA o bitstream da v3.0, com o núcleo multiciclo ou o pipeline ([releases do RISC-V](https://github.com/RISC-V-Azedinha/RISC-V/releases)). Com um bitstream v2.x, use a versão anterior da GUI.

### Multiciclo ou pipeline

A aba RV32I emula os dois núcleos do SoC, escolhidos em **Núcleo**, no alto do editor:

- **Multiciclo:** cada clock executa um estágio da instrução atual, na máquina de estados do núcleo multiciclo (3 a 5 ciclos por instrução).
- **Pipeline:** cada clock avança os 5 estágios ao mesmo tempo, cada um numa instrução diferente. A faixa de estágios mostra a instrução de cada um, o editor marca cada uma com a cor do seu estágio, e o console explica os eventos do ciclo: o encaminhamento (EX/MEM → EX e MEM/WB → EX), a bolha do *load-use*, a previsão estática BTFN (o `j` e os desvios para trás redirecionam em ID) e o descarte quando a previsão erra. No fim, o console mostra o CPI.

No modo placa, a GUI lê o núcleo do bitstream (pelo `sysid`) ao enviar o programa e trava a escolha nele. Na placa, um passo executa uma instrução inteira nos dois núcleos, porque o depurador para o núcleo entre instruções.

No laboratório de I/O, o código em C pode usar a HAL de GPIO do BSP (`#include "hal/hal_gpio.h"`): `hal_gpio_set_dir`, `hal_gpio_write`, `hal_gpio_read`, `hal_leds_write`, `hal_seg7_write_dec`, `hal_rgb_set` etc.

## Depuração na placa

Com o bitstream **v2.1 ou posterior**, a GUI usa o depurador para o GDB do SoC, pela mesma porta USB:

- **Aba RV32I:** o programa vai direto para a RAM, sem o bootloader, e é conferido depois do envio; até **quatro breakpoints** (botão direito no editor); o painel de memória mostra a **memória da placa**, com as palavras que o programa acessa; o console mostra o motivo de cada parada, as instruções executadas (`minstret`) e as exceções (`mcause` e `mtval`), como um `sw` fora do mapa de memória.
- **Aba I/O:** o botão **Servidor GDB** libera a placa para o `riscv-none-elf-gdb` (ou o VS Code) em `localhost:3333`, para depurar o programa em C enviado pelo *Compile & Flash* linha a linha:

```bash
riscv-none-elf-gdb build/fpga/bin/gui_io_temp.elf -ex "target extended-remote :3333"
(gdb) monitor reset halt
(gdb) break main
(gdb) continue
```

Com um bitstream anterior, a aba RV32I volta ao modo antigo (um breakpoint, envio pelo bootloader) e o servidor do GDB não é iniciado. O servidor é o mesmo do SoC: `core/gdbserver.py` é uma cópia de `tools/gdbserver.py` do [repositório RISC-V](https://github.com/RISC-V-Azedinha/RISC-V), e deve ser atualizado junto com ele.

O executável já inclui o GCC RISC-V (xPack `riscv-none-elf-gcc`, com o `riscv-none-elf-gdb`) usado pela aba **I/O**; ele é adicionado ao `PATH` da aplicação automaticamente, sem instalação extra.

Rodando pelo código-fonte, a aba **I/O** usa o toolchain do sistema (`riscv64-unknown-elf-gcc`, ex.: pacotes `gcc-riscv64-unknown-elf` e `picolibc-riscv64-unknown-elf` no Ubuntu) ou uma cópia local baixada com:

```bash
python3 tools/fetch_toolchain.py
```

## Como rodar a aplicação

1. Crie o ambiente virtual:
```bash
python3 -m venv .venv
```

2. Ative o ambiente:
```bash
source .venv/bin/activate
```

3. Instale as dependências:
```bash
pip3 install -r requirements.txt
```

4. Execute o script de entrada:
```bash
python3 main.py
```

> Para usar as abas que dependem de hardware real (Upload FPGA, Sync Hardware, OS Console, NN Inference), é necessário ter a placa FPGA conectada via USB/serial.

## Roteiro de Experimentos

O roteiro das aulas práticas está em [`docs/roteiro_experimentos.tex`](docs/roteiro_experimentos.tex). A cada push em `main` que altere `docs/`, o GitHub Actions compila o PDF e o publica no GitHub Pages: [Roteiro (PDF)](https://risc-v-azedinha.github.io/GUI-TCC/roteiro_experimentos.pdf).

Para compilar localmente no VS Code, use a extensão **LaTeX Workshop** (configurada em `.vscode/settings.json`). Pela linha de comando:

```bash
cd docs && latexmk -xelatex -outdir=../build/latex roteiro_experimentos.tex
```

Os arquivos intermediários e o PDF ficam em `build/latex/`, que é ignorado pelo git.

## Publicando uma release

Envie uma tag de versão; o workflow `.github/workflows/release.yml` gera o executável Windows com PyInstaller e cria a release com o `.zip`:

```bash
git tag v1.0.0
git push origin v1.0.0
```