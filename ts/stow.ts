#!/usr/bin/env dev-node

import { spawnSync, type SpawnSyncReturns } from 'node:child_process';
import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { Command } from 'commander';
import { parse as parseYaml } from 'yaml';

type Stowable = {
  source: string;
  target: string;
  // Link each file rather than a whole directory the target lacks.
  no_folding?: boolean;
};

type StowableConfig = {
  source: string;
  target: string | string[];
  no_folding?: boolean;
};

type StowConfig = {
  targets: StowableConfig[];
};

type RegisteredProject = {
  name: string;
  configPath: string;
  root: string;
  config: StowConfig;
};

const REGISTRY_DIR = path.join(os.homedir(), '.config', 'mystow');

function getBin(name: string): string {
  const command = spawnSync('which', [name], { encoding: 'utf8' });

  if (command.status !== 0) {
    throw new Error(`${name} not on path`);
  }

  return command.stdout.trim();
}

function resolveTilde(filePath: string): string {
  const home = process.env.HOME;
  if (!home) {
    throw new Error('HOME environment variable not set');
  }

  if (filePath === '~') {
    return home;
  }

  if (filePath.startsWith('~/')) {
    return path.join(home, filePath.slice(2));
  }

  return filePath;
}

function loadConfig(configPath: string): StowConfig {
  const content = fs.readFileSync(configPath, 'utf8');
  const config = parseYaml(content) as StowConfig;

  if (!config.targets || !Array.isArray(config.targets)) {
    throw new Error('Config must have a "targets" array');
  }

  for (const entry of config.targets) {
    if (!entry || typeof entry.source !== 'string') {
      throw new Error('Each target entry must have a string "source"');
    }

    const targets = Array.isArray(entry.target) ? entry.target : [entry.target];
    if (
      targets.length === 0 ||
      !targets.every((target) => typeof target === 'string')
    ) {
      throw new Error(
        'Each target entry must have a string "target" or array of strings',
      );
    }
  }

  return config;
}

function expandTargets(config: StowConfig): Stowable[] {
  return config.targets.flatMap(({ source, target, no_folding }) => {
    const targets = Array.isArray(target) ? target : [target];
    return targets.map((resolvedTarget) => ({
      source,
      target: resolvedTarget,
      no_folding,
    }));
  });
}

function getDefaultConfigPath(): string {
  const dotfilesHome = process.env.DOTFILES_HOME;
  if (!dotfilesHome) {
    throw new Error(
      'DOTFILES_HOME environment variable not set and no config file provided',
    );
  }
  return path.join(dotfilesHome, 'stow.yaml');
}

function getConfigPath(): string {
  const localConfig = path.join(process.cwd(), 'stow.yaml');
  try {
    fs.statSync(localConfig);
    return localConfig;
  } catch {
    return getDefaultConfigPath();
  }
}

const STOW_BIN = getBin('stow');

function stow(
  root: string,
  { source, target, no_folding }: Stowable,
  adopt: boolean,
  del: boolean,
  dryRun = false,
  pipe = false,
): SpawnSyncReturns<string> {
  // GNU stow only accepts single-level package names, so for multi-level
  // sources like "configs/ssh", use the parent as cwd and basename as package
  const stowDir = path.join(root, path.dirname(source));
  const pkg = path.basename(source);
  const resolved = path.join(stowDir, pkg);
  const resolvedTarget = resolveTilde(target);

  try {
    fs.statSync(resolved);
  } catch {
    throw new Error(`source ${resolved} not found`);
  }

  try {
    fs.statSync(resolvedTarget);
  } catch {
    fs.mkdirSync(resolvedTarget, { recursive: true, mode: 0o755 });
  }

  const args = [
    '-v',
    '-R',
    '--dotfiles',
    '-t',
    path.resolve(resolvedTarget),
    pkg,
  ];

  if (no_folding) {
    args.unshift('--no-folding');
  }

  if (dryRun) {
    args.unshift('-n');
  }

  if (adopt) {
    args.splice(dryRun ? 4 : 3, 0, '--adopt');
  }

  if (del) {
    const idx = args.indexOf('-R');
    args.splice(idx, 1, '-D');
  }

  const result = spawnSync(STOW_BIN, args, {
    cwd: stowDir,
    encoding: 'utf8',
    stdio: pipe ? 'pipe' : 'inherit',
  });
  if (result.status !== 0) {
    throw new Error(`stow failed`);
  }
  return result;
}

function registerProject(configPath: string, name?: string): void {
  const resolved = path.resolve(configPath);

  // Validate the config loads properly
  loadConfig(resolved);

  const projectName = name || path.basename(path.dirname(resolved));

  fs.mkdirSync(REGISTRY_DIR, { recursive: true });

  const linkPath = path.join(REGISTRY_DIR, projectName);

  // Remove existing symlink if present
  try {
    fs.lstatSync(linkPath);
    fs.unlinkSync(linkPath);
  } catch {
    // doesn't exist, that's fine
  }

  fs.symlinkSync(resolved, linkPath);
  console.log(`Registered "${projectName}" -> ${resolved}`);
}

function listRegisteredProjects(): RegisteredProject[] {
  try {
    fs.statSync(REGISTRY_DIR);
  } catch {
    return [];
  }

  const projects: RegisteredProject[] = [];

  for (const entry of fs.readdirSync(REGISTRY_DIR, { withFileTypes: true })) {
    const linkPath = path.join(REGISTRY_DIR, entry.name);
    try {
      const configPath = fs.readlinkSync(linkPath);
      // Validate symlink target exists
      fs.statSync(configPath);
      const config = loadConfig(configPath);
      projects.push({
        name: entry.name,
        configPath,
        root: path.dirname(configPath),
        config,
      });
    } catch {
      console.warn(`Warning: stale registry entry "${entry.name}", skipping`);
    }
  }

  projects.sort((a, b) => a.name.localeCompare(b.name));
  return projects;
}

function isStowed(root: string, stowable: Stowable): boolean {
  // Dry-run a restow: stow emits UNLINK lines for already-stowed items
  try {
    const result = stow(root, stowable, false, false, true, true);
    return result.stderr.includes('UNLINK:');
  } catch {
    return false;
  }
}

async function interactiveMode(
  projects: RegisteredProject[],
): Promise<void> {
  const { checkbox } = await import('@inquirer/prompts');

  if (projects.length === 0) {
    console.log(
      'No registered projects. Use "stow! register" to register a project.',
    );
    return;
  }

  let selectedProjects: RegisteredProject[];
  if (projects.length === 1) {
    selectedProjects = projects;
  } else {
    try {
      const selectedNames: string[] = await checkbox({
        message: 'Select projects to manage',
        choices: projects.map((p) => ({
          name: p.name,
          value: p.name,
        })),
      });

      selectedProjects = projects.filter((p) => selectedNames.includes(p.name));
    } catch (e) {
      if (e instanceof Error && e.name === 'ExitPromptError') {
        return;
      }
      throw e;
    }

    if (selectedProjects.length === 0) {
      console.log('No projects selected.');
      return;
    }
  }

  for (const project of selectedProjects) {
    const stowables = expandTargets(project.config);
    const stowStates = stowables.map((t) => ({
      stowable: t,
      wasStowed: isStowed(project.root, t),
    }));

    let selected: string[];
    try {
      selected = await checkbox({
        message: `[${project.name}] Toggle items`,
        choices: stowStates.map(({ stowable, wasStowed }) => ({
          name: `${stowable.source} -> ${stowable.target}`,
          value: `${stowable.source}\0${stowable.target}`,
          checked: wasStowed,
        })),
      });
    } catch (e) {
      if (e instanceof Error && e.name === 'ExitPromptError') {
        return;
      }
      throw e;
    }

    for (const { stowable, wasStowed } of stowStates) {
      const nowSelected = selected.includes(
        `${stowable.source}\0${stowable.target}`,
      );

      if (!wasStowed && nowSelected) {
        console.log(`Stowing ${stowable.source} -> ${stowable.target}...`);
        stow(project.root, stowable, false, false);
      } else if (wasStowed && !nowSelected) {
        console.log(`Unstowing ${stowable.source} -> ${stowable.target}...`);
        stow(project.root, stowable, false, true);
      }
    }
  }
}

function projectFromConfig(configPath: string): RegisteredProject {
  const resolved = path.resolve(configPath);
  const config = loadConfig(resolved);
  return {
    name: path.basename(path.dirname(resolved)),
    configPath: resolved,
    root: path.dirname(resolved),
    config,
  };
}

async function main() {
  const program = new Command();

  program
    .name('stow!')
    .description('Manage dotfiles with GNU Stow')
    .option('-c, --config <path>', 'path to stow.yaml config file')
    .option('-y, --yes', 'non-interactive mode, stow all targets', false)
    .option('-d, --delete', 'delete existing links', false)
    .option('-a, --adopt', 'adopt existing files into stow directory', false)
    .action(async () => {
      const opts = program.opts<{
        config?: string;
        yes: boolean;
        delete: boolean;
        adopt: boolean;
      }>();

      // -c narrows to a single project, otherwise use all registered projects
      const projects = opts.config
        ? [projectFromConfig(opts.config)]
        : listRegisteredProjects();

      if (opts.yes) {
        for (const project of projects) {
          for (const t of expandTargets(project.config)) {
            stow(project.root, t, opts.adopt, opts.delete);
          }
        }
        return;
      }

      await interactiveMode(projects);
    });

  // register subcommand
  program
    .command('register [name]')
    .description('Register a project in the stow registry')
    .option('-c, --config <path>', 'path to stow.yaml config file')
    .action((name: string | undefined, opts: { config?: string }) => {
      const configPath = opts.config || getConfigPath();
      registerProject(configPath, name);
    });

  await program.parseAsync(process.argv.slice(2), { from: 'user' });
}

await main();
