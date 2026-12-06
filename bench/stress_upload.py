"""Exercise a local SheetTwin server with reproducible synthetic files (Linux).

Each case starts with an empty data directory and a new server. The RSS guard
terminates only the benchmark server, and the report keeps completed stages.
"""
from __future__ import annotations

import argparse
import csv
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
from openpyxl import Workbook


def make_source(work: Path, rows: int, columns: int, formulas: bool) -> Path:
    if formulas:
        path = work / "formula_chain.xlsx"
        book = Workbook(write_only=True)
        sheet = book.create_sheet("Chain")
        sheet.append(["Input", "Running total"])
        sheet.append([2, "=A2"])
        for row in range(3, rows + 2):
            sheet.append([row, f"=B{row - 1}+A{row}+{row}"])
        book.save(path)
    else:
        path = work / f"stress_{rows}x{columns}.csv"
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["Record"] + [f"Measure {col}" for col in range(1, columns)])
            for row in range(1, rows + 1):
                writer.writerow([f"R{row:07}"] + [(row * col * 137) % 100_000 for col in range(1, columns)])
    return path


class MemoryWatch:
    def __init__(self, process: subprocess.Popen, limit_mib: int):
        self.process = process
        self.limit_mib = limit_mib
        self.peak_mib = 0.0
        self.killed = False
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.sample, daemon=True)

    def sample(self) -> None:
        status = Path(f"/proc/{self.process.pid}/status")
        while not self.stop.is_set():
            try:
                lines = status.read_text().splitlines()
            except (OSError, ProcessLookupError):
                break
            rss_kib = next((int(line.split()[1]) for line in lines if line.startswith("VmRSS:")), 0)
            self.peak_mib = max(self.peak_mib, rss_kib / 1024)
            if rss_kib > self.limit_mib * 1024:
                self.killed = True
                self.process.kill()
                break
            self.stop.wait(0.05)


def request(client: httpx.Client, method: str, url: str, *, read_json: bool = True, **kwargs):
    start = time.perf_counter()
    with client.stream(method, url, **kwargs) as response:
        response.raise_for_status()
        if read_json:
            content = response.read()
            data = response.json()
            size = len(content)
        else:
            size = sum(len(chunk) for chunk in response.iter_bytes())
            data = None
    return data, {"seconds": round(time.perf_counter() - start, 3), "bytes": size}


def run_case(rows: int, columns: int, formulas: bool, args: argparse.Namespace) -> dict:
    with tempfile.TemporaryDirectory(prefix="sheettwin-stress-") as tmp:
        work = Path(tmp)
        source = make_source(work, rows, columns, formulas)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        data = work / "data"
        timings = {}
        record = {"file": source.name, "rows": rows, "columns": columns, "file_bytes": source.stat().st_size,
                  "stages": timings}
        with (work / "server.log").open("w+") as log:
            server = subprocess.Popen([sys.executable, "-m", "sheetir.cli", "serve", "--port", str(port),
                                       "--data", str(data)], stdout=log, stderr=subprocess.STDOUT)
            memory = MemoryWatch(server, args.rss_mib)
            memory.thread.start()
            stage = "startup"
            start = time.perf_counter()
            try:
                with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=args.timeout, trust_env=False) as client:
                    for _ in range(100):
                        try:
                            if client.get("/openapi.json", timeout=1).is_success:
                                break
                        except httpx.TransportError:
                            pass
                        if server.poll() is not None:
                            raise RuntimeError(f"server exited with {server.returncode}")
                        time.sleep(0.1)
                    else:
                        raise TimeoutError("server did not start")
                    stage = "upload"
                    start = time.perf_counter()
                    with source.open("rb") as attachment:
                        uploaded, timings[stage] = request(client, "POST", "/api/workbooks",
                                                           files={"file": (source.name, attachment)})
                    record["upload_peak_rss_mib"] = round(memory.peak_mib)
                    record["parse_status"] = uploaded["status"]
                    record["catalog"] = uploaded.get("catalog")
                    if uploaded["failed"]:
                        raise RuntimeError(str(uploaded["error"]))
                    expected = (rows + 1) * columns
                    record["cells"] = uploaded["counts"]["cells"]
                    if record["cells"] != expected:
                        raise ValueError(f"ingested {record['cells']} cells, expected {expected}")
                    folder = data / uploaded["id"]
                    record["stored_bytes"] = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
                    base = f"/api/workbooks/{uploaded['id']}"
                    sheet = "Chain" if formulas else source.stem
                    endpoints = [
                        ("summary", "GET", "/summary", {}),
                        ("issues", "GET", "/issue-page", {}),
                        ("charts", "GET", "/charts", {}),
                        ("graph", "GET", "/graph", {}),
                        ("sql", "POST", "/sql", {"json": {"query": "SELECT COUNT(*) FROM cells"}}),
                        ("layout", "GET", "/layout", {}),
                        ("sheet", "GET", "/sheet", {"params": {"name": sheet}}),
                    ]
                    if formulas:
                        endpoints.insert(4, ("trace", "GET", "/graph", {"params": {"cell": "Chain!B100"}}))
                    for stage, method, suffix, kwargs in endpoints:
                        start = time.perf_counter()
                        result, timings[stage] = request(client, method, base + suffix, read_json=stage != "sheet", **kwargs)
                        if stage == "sql" and result["rows"] != [[expected]]:
                            raise ValueError(f"wrong SQL count: {result['rows']}")
                        if stage == "charts":
                            timings[stage]["sample_rows"] = [len(t["rows"]) for t in result["tables"]]
                        if stage == "graph":
                            timings[stage].update(nodes=len(result["nodes"]), total_nodes=result.get("total_nodes"),
                                                  edges=len(result["edges"]), total_edges=result.get("total_edges"))
                        if stage == "issues":
                            timings[stage].update(shown=len(result["issues"]), count=sum(result["counts"].values()))
                record["status"] = "pass"
            except (httpx.HTTPError, OSError, RuntimeError, ValueError) as error:
                record.update(status="stopped" if memory.killed or isinstance(error, httpx.TimeoutException) else "failed",
                              stopped_at=stage, stopped_seconds=round(time.perf_counter() - start, 3),
                              reason=f"RSS exceeded {args.rss_mib} MiB" if memory.killed else f"{type(error).__name__}: {error}")
                log.seek(0)
                if server.poll() is not None:
                    record["server_exit_code"] = server.returncode
                if not memory.killed:
                    record["log_tail"] = log.read().splitlines()[-8:]
            finally:
                memory.stop.set()
                memory.thread.join()
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        server.kill()
                server.wait()
                record["peak_rss_mib"] = round(memory.peak_mib)
        return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="+", help="CSV dimensions ROWSxCOLS or XLSX formula chain chain:ROWS")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rss-mib", type=int, default=6500, help="stop the isolated server above this RSS")
    parser.add_argument("--timeout", type=float, default=180, help="HTTP client timeout in seconds")
    args = parser.parse_args()
    if not Path("/proc/self/status").exists():
        parser.error("this benchmark requires Linux /proc for the RSS guard")

    results = {"rss_limit_mib": args.rss_mib, "http_timeout_seconds": args.timeout, "cases": []}
    for case in args.cases:
        formulas = case.startswith("chain:")
        rows, columns = (int(case.split(":")[1]), 2) if formulas else map(int, case.split("x"))
        result = run_case(rows, columns, formulas, args)
        results["cases"].append(result)
        args.output.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
