"""
cli.py - the command-line interface.

Run it with:  python -m blast_radius <command> [options]

Commands:
    ingest   read the YAML (manifests + CI workflows) and (re)build data/blast-radius.rl
    impact   show what is affected if you change something, e.g. secret/redis-cart-auth
    missing  list Services that are called but do not exist
    stats    count nodes and relationships in the graph
    demo     ingest + a few example impact reports
    site     write the showcase web page (docs/index.html) from the graph
"""

from __future__ import annotations

import argparse  # Python's built-in library for command-line options
import json  # to print machine-readable output with --json
import sys  # to exit with an error code

import relate  # only for relate.OperationalError (e.g. "storage locked")
from rich.console import Console  # pretty, coloured terminal output
from rich.tree import Tree  # draws the impact report as a tree

from . import graph, parse, queries, site

DEFAULT_MANIFESTS = "sample-app/manifests"  # where the example YAML lives
DEFAULT_WORKFLOWS = "sample-app/workflows"  # example GitHub Actions pipelines (use .github/workflows for a real repo)
console = Console()  # one shared object that prints to the terminal


def cmd_ingest(args: argparse.Namespace) -> None:
    """Parse the YAML folder and write the graph file."""
    resources = parse.load_resources(args.manifests)  # YAML -> list of dicts
    workflows = parse.load_workflows(args.workflows)  # pipeline YAML -> {name: dict}; {} if the folder is missing
    facts = parse.extract_facts(resources, workflows)  # dicts -> nodes + edges
    try:
        conn = graph.open_db(args.db)  # open (or create) the .rl file
    except relate.OperationalError as e:
        if "locked" not in str(e):
            raise  # some other problem: show the full error
        # Another process has the file open, usually the MCP server from .mcp.json (an AI agent session).
        console.print(f"[red]{args.db} is in use by another program[/red], most likely the Relate MCP server "
                      "started by your AI agent. Stop it (in Claude Code: /mcp, then disable 'relate'), "
                      "run ingest again, then re-enable it.")
        sys.exit(1)
    graph.load_facts(conn, facts)  # write nodes + edges
    counts = graph.stats(conn)  # count what we stored
    conn.close()  # close() also saves (checkpoints) the file
    console.print(f"[green]Loaded {len(resources)} Kubernetes objects and {len(workflows)} workflows into {args.db}[/green]")
    console.print(counts)


def _with_kind(name: str, report: dict) -> str:
    """'kafka' -> 'kafka [dim](StatefulSet)[/dim]'. Deployments are the common case, so they get no tag."""
    kind = report["kinds"].get(name, "Deployment")
    return name if kind == "Deployment" else f"{name} [dim]({kind})[/dim]"


def print_impact(report: dict) -> None:
    """Draw one impact report as a coloured tree."""
    t = report["target"]
    tree = Tree(f"[bold]Blast radius of {t['kind']} [cyan]{t['name']}[/cyan] (namespace {t['namespace']})[/bold]")
    if not report["found"]:
        tree.add("[yellow]Nothing found - check the kind and name, or run 'ingest' first.[/yellow]")
        console.print(tree)
        return

    direct = tree.add("[red]Directly affected[/red]")
    for d in report["directly_affected"]:
        direct.add(_with_kind(d, report))

    up = tree.add("[magenta]Upstream callers (also feel the impact)[/magenta]")
    for name, hops in report["upstream_callers"].items():
        up.add(f"{_with_kind(name, report)}  [dim]({hops} hop{'s' if hops > 1 else ''} away)[/dim]")
    if not report["upstream_callers"]:
        up.add("[dim]none[/dim]")

    pub = tree.add("[blue]Public entry points[/blue]")
    for p in report["public_entry_points"]:
        pub.add(f"Ingress {p['ingress']} ({p['host']}) -> Service {p['service']} -> {p['workload']}")
    if not report["public_entry_points"]:
        pub.add("[dim]not customer-facing[/dim]")

    teams = tree.add("[green]Teams to notify[/green]")
    for team, deps in report["teams_to_notify"].items():
        teams.add(f"{team}: {', '.join(deps)}")

    ci = tree.add("[cyan]Build pipelines (ship the fix / may fail)[/cyan]")
    for wf, deps in report["build_pipelines"].items():
        ci.add(f"{wf}: {', '.join(deps)}")
    if not report["build_pipelines"]:
        ci.add("[dim]no pipeline builds these images (third-party image or built elsewhere)[/dim]")

    console.print(tree)


def cmd_impact(args: argparse.Namespace) -> None:
    """Answer: if I change args.target, what is affected?"""
    conn = graph.open_db(args.db, read_only=True)  # read-only: this command never changes data
    try:
        report = queries.impact(conn, args.target, args.namespace)
    except ValueError as e:  # bad target text, e.g. 'foo/bar'
        console.print(f"[red]{e}[/red]")
        sys.exit(2)  # non-zero exit code = error, useful for scripts and CI
    finally:
        conn.close()  # 'finally' runs even if there was an error
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print_impact(report)


def cmd_missing(args: argparse.Namespace) -> None:
    """List Services that are called but not defined."""
    conn = graph.open_db(args.db, read_only=True)
    rows = queries.missing_dependencies(conn)
    conn.close()
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    if not rows:
        console.print("[green]No missing Services.[/green]")
    for r in rows:
        console.print(f"[yellow]Service '{r['service']}' does not exist[/yellow] but {r['caller']} calls it via {r['env_var']}")


def cmd_stats(args: argparse.Namespace) -> None:
    """Show how many nodes and relationships the graph has."""
    conn = graph.open_db(args.db, read_only=True)
    console.print(graph.stats(conn))
    conn.close()


def cmd_demo(args: argparse.Namespace) -> None:
    """Build the graph, then show a few interesting impact reports."""
    cmd_ingest(args)
    for target in [
        "secret/redis-cart-auth",  # small: one database password
        "secret/postgres-orders-credentials",  # big: a shared database reaches the public shop
        "workflow/_build-and-push",  # CI: the shared build workflow most pipelines reuse
        "action/actions/checkout@v3",  # CI: an old action version only legacy pipelines still use
    ]:
        console.rule(target)  # a horizontal line with a title
        args.target = target
        cmd_impact(args)
    console.rule("missing dependencies")
    cmd_missing(args)


def cmd_site(args: argparse.Namespace) -> None:
    """Write the one-page showcase from the graph (run 'ingest' first)."""
    data = site.write_site(args.db, args.out, args.repo_url)  # asks the graph every question, saves HTML
    console.print(f"[green]Wrote {args.out} with {len(data['reports'])} impact reports.[/green] Open it in a browser.")


def build_parser() -> argparse.ArgumentParser:
    """Describe every command and option for argparse."""
    p = argparse.ArgumentParser(prog="blast-radius", description="What breaks if I change this Kubernetes resource?")
    p.add_argument("--db", default=str(graph.DEFAULT_DB_PATH), help="path to the Relate graph file")
    p.add_argument("--json", action="store_true", help="print JSON instead of a tree (for scripts and AI agents)")
    sub = p.add_subparsers(dest="command", required=True)  # one sub-command is required

    s = sub.add_parser("ingest", help="build the graph from YAML")
    s.add_argument("--manifests", default=DEFAULT_MANIFESTS, help="folder with Kubernetes YAML")
    s.add_argument("--workflows", default=DEFAULT_WORKFLOWS, help="folder with GitHub Actions workflows")
    s.set_defaults(func=cmd_ingest)  # which function runs for this command

    s = sub.add_parser("impact", help="show the blast radius of a change")
    s.add_argument("target", help="kind/name, e.g. secret/redis-cart-auth, deployment/cartservice, statefulset/kafka, workflow/_build-and-push")
    s.add_argument("-n", "--namespace", default=parse.DEFAULT_NAMESPACE)
    s.set_defaults(func=cmd_impact)

    s = sub.add_parser("missing", help="Services that are called but do not exist")
    s.set_defaults(func=cmd_missing)

    s = sub.add_parser("stats", help="count nodes and relationships")
    s.set_defaults(func=cmd_stats)

    s = sub.add_parser("demo", help="ingest + example reports")
    s.add_argument("--manifests", default=DEFAULT_MANIFESTS)
    s.add_argument("--workflows", default=DEFAULT_WORKFLOWS)
    s.add_argument("-n", "--namespace", default=parse.DEFAULT_NAMESPACE)
    s.set_defaults(func=cmd_demo)

    s = sub.add_parser("site", help="write the showcase web page from the graph")
    s.add_argument("--out", default="docs/index.html", help="where to write the page (GitHub Pages serves docs/)")
    s.add_argument("--repo-url", default=site.DEFAULT_REPO_URL, help="GitHub link shown on the page")
    s.set_defaults(func=cmd_site)
    return p


def main(argv: list[str] | None = None) -> None:
    """Entry point: read the command line and run the matching function."""
    args = build_parser().parse_args(argv)
    args.func(args)
