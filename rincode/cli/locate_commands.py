"""Offline Python source localization with no model, API key or agent setup."""

import json
import subprocess
from dataclasses import asdict
from pathlib import Path

import typer

from rincode.locator.workspace import WorkspaceIndex


def register(app: typer.Typer) -> None:
    @app.command("locate")
    def locate(
        query: str = typer.Argument(..., help="Describe a symptom, or pass - to read a traceback from stdin."),
        project: Path = typer.Option(Path("."), "--project", "-C", exists=True, file_okay=False),
        limit: int = typer.Option(5, "--limit", "-n", min=1, max=20),
        as_json: bool = typer.Option(False, "--json", help="Output structured, workspace-relative matches."),
    ) -> None:
        """Locate Python implementation files for an issue without invoking a model."""
        from rincode.locator.ranking import MAX_QUERY

        if query == "-":
            query = typer.get_text_stream("stdin").read(MAX_QUERY + 1)
        try:
            result = WorkspaceIndex(project).search(query, limit)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            typer.echo(f"Search failed: {exc}", err=True)
            raise typer.Exit(2) from exc
        if as_json:
            typer.echo(json.dumps(asdict(result), ensure_ascii=False, indent=2))
            return
        typer.echo(f"{result.indexed} Python files searched, {result.skipped} skipped.")
        if not result.matches:
            typer.echo("No matching Python files. Try adding an identifier or traceback.")
        for i, hit in enumerate(result.matches, 1):
            location = hit.path + (f":{hit.line}" if hit.line else "")
            evidence = [f"defines {hit.symbol}"] if hit.symbol else []
            if hit.path_match:
                evidence.append("path in query")
            evidence.extend(hit.matched)
            typer.echo(f"{i}. {location}  {' · '.join(evidence)}")
