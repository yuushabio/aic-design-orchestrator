# ANALACE Kernel backend (`analace-kernel`)

An optional backend that runs placement, routing and verification through the ANALACE Kernel, a
headless layout engine that is provided separately by the AICL side. AICDO does not include,
import or copy it: it starts the kernel's worker command as a subprocess and talks to it over
stdio (JSON lines, protocol `aicl.headless/1`). The worker describes its own engines and options,
and the stage forms show what it reports.

The backend is unavailable until the kernel is installed. Everything else in AICDO works without it.

Capabilities: layout (session layouts and abstract cells), placing, routing and verification. It
has no simulation, no netlist or generator operations and no ARC placer. It is the editor-free
sibling of the [AICL Co-Pilot Studio backend](aicl-copilot-studio.md): no editor, no token, no browser.

## Setup

1. Install the ANALACE Kernel as instructed by the AICL side, so that one of these exists:
   - `analace-kernel-headless` on `PATH`, or
   - a checkout with a virtualenv at `<work_dir>/.venv`, containing the `analace_kernel` package.
2. Point AICDO at it in `.aicdo/config.toml` (machine-local settings, not `aicdo.toml`):

```toml
[backends.analace-kernel]
work_dir = "/path/to/analace-kernel"      # directory with the kernel and its setup/ folder
# command = ["analace-kernel-headless", "serve"]   # argv list, or one string split like a shell
# env     = { AICL_PDK_ROOT_IHPSG13G2 = "/path/to/IHP-Open-PDK/ihp-sg13g2" }
# timeout_s = 1800                         # per operation; a request can override it
# klayout = "klayout"                      # used for the pin analysis of abstract cells
```

Settings keys:

| key | meaning |
|---|---|
| `work_dir` | Kernel directory. Also exported to the worker as `AICL_COP_WORK_DIR`; the default command is looked up here. |
| `command` | Worker command (list or string). Default: `analace-kernel-headless serve` from `PATH`, else the console script or interpreter of `<work_dir>/.venv`. |
| `env` | Extra environment variables for the worker, for example PDK roots (`AICL_PDK_ROOT`, `AICL_PDK_ROOT_IHPSG13G2`, `AICL_PDK_ROOT_SKY130A`) or `AICL_KLAYOUT_BIN`. These can also come from the kernel's own `setup/config.env`. |
| `timeout_s` | Time limit per operation in seconds. |
| `klayout` | KLayout binary for the pin analysis of abstract cells. |

Building, placing, routing and GDS export need no PDK. DRC and LVS do.

Check the setup with `aicdo backends probe analace-kernel`. It prints the protocol version, the
kernel version, the placers and routers, the processes and the worker log path.

## Notes

- The worker starts on the first job of a project, restarts after a crash and stops when AICDO
  exits. Its stderr goes to `<project>/.aicdo/analace-kernel/worker.log`.
- One worker is one session. Its designs live in memory and are rebuilt on demand if the worker
  restarts or the PDK changes.
- Check outputs and exports go to `<project>/.aicdo/analace-kernel/library/`.
- Placing and routing options come from the worker's own catalogue, so they depend on the
  kernel version.

## Tests

`tests/integration/test_analace_kernel.py` runs against a real kernel. It is skipped unless
`AICL_COP_WORK_DIR` points to one.
