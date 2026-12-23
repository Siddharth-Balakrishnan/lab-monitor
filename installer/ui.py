"""Rich/Questionary terminal presentation; no privileged installation logic."""
from __future__ import annotations

import os
from pathlib import Path
from rich.ansi import AnsiDecoder
from rich.console import Console
from rich.panel import Panel
from rich.text import Text
from rich.progress import Progress, BarColumn, TextColumn
import questionary

from agent.diagnostics import Check
from installer.core import Plan, paths


def console() -> Console:
    forced = os.environ.get('LAB_MONITOR_FORCE_COLOR') == '1'
    reduced = os.environ.get('LAB_MONITOR_REDUCED_COLOR') == '1'
    truecolor = forced or os.environ.get('COLORTERM', '').lower() in {'truecolor', '24bit'}
    return Console(force_terminal=forced or None, color_system='256' if reduced else 'truecolor' if truecolor else None)


def header(out: Console, bundle: Path, *, plain: bool = False) -> None:
    width = out.width
    if plain or width < 60 or not out.is_terminal or os.environ.get('NO_COLOR'):
        out.print('RIT | LAB MONITOR')
        out.print('Rajalakshmi Institute of Technology | Research Center for AI')
        out.print()
        return
    else:
        label = 'wide' if width >= 110 else 'standard' if width >= 90 else 'narrow'
        theme = 'light' if os.environ.get('LAB_MONITOR_THEME') == 'light' else 'dark'
        mode = '256' if os.environ.get('LAB_MONITOR_REDUCED_COLOR') == '1' else 'truecolor'
        asset = bundle / 'branding' / f'rit-{label}-{theme}-{mode}.ans'
        if asset.exists():
            for line in asset.read_text().splitlines():
                for segment in AnsiDecoder().decode(line):
                    out.print(segment, overflow='crop', no_wrap=True)
        else:
            out.print('RIT | LAB MONITOR')
    out.print('[bold #2479a8]LAB MONITOR[/bold #2479a8]' if not plain else 'LAB MONITOR')
    out.print('Rajalakshmi Institute of Technology · Research Center for AI')
    out.print()


def checks(out: Console, items: list[Check]) -> None:
    colors={'PASS':'green','FAIL':'red','WARNING':'yellow','SKIPPED':'dim'}
    for check in items:
        out.print(f'[{colors[check.status]}]{check.status:7}[/] {check.name}: {check.message}')
        if check.action and check.status != 'PASS': out.print(f'         {check.action}', style='dim')


def summary(out: Console, plan: Plan) -> None:
    data, app = paths(plan.system)
    lines = [f'Computer: {plan.display_name} ({plan.system_hostname})', f'Laboratory: {plan.laboratory_id}',
             f'Node: {plan.heartbeat_node_url}', f'Device UUID: {plan.device_id}', f'Version: {plan.version}',
             f'Trusted node CA: {plan.ca_bundle or "System trust store"}',
             f'Application: {app}', f'Persistent data: {data}',
             'Action: upgrade' if plan.upgrade else 'Action: new installation']
    out.print(Panel('\n'.join(lines), title='Installation summary', border_style='#2479a8'))


def choose(title: str, choices: list[str]) -> str | None:
    return questionary.select(title, choices=choices, use_shortcuts=False, pointer='❯', qmark='›').ask()


def ask_text(title: str, default: str = '') -> str | None:
    return questionary.text(title, default=default).ask()


def confirm(title: str, default: bool = False) -> bool | None:
    return questionary.confirm(title, default=default).ask()


def installation_progress(out: Console, operation) -> None:
    stages = ['Stopping existing service if needed', 'Creating persistent directories and ownership', 'Installing root-managed Python runtime', 'Installing application files', 'Installing dependencies from local wheelhouse', 'Validating application as service account', 'Saving machine configuration', 'Registering native service', 'Starting native service']
    with Progress(TextColumn('{task.description}'), BarColumn(), TextColumn('{task.completed}/{task.total}'), console=out) as progress:
        task = progress.add_task('Preparing installation', total=len(stages))
        done = set()
        def update(message: str) -> None:
            if message in stages and message not in done:
                done.add(message)
                progress.update(task, completed=len(done), description=message)
            else:
                out.print(message)
        operation(update)
