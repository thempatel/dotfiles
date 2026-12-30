import { spawn } from 'node:child_process';
import { readFile } from 'node:fs/promises';

const decoder = new TextDecoder();

export function toString(bytes: Uint8Array): string {
  return decoder.decode(bytes);
}

export function errFromStdErr(stderr: Uint8Array): Error {
  return new Error(`${toString(stderr)}`);
}

type CommandOptions = {
  args?: string[];
  cwd?: string;
};

type CommandResult = {
  success: boolean;
  code: number | null;
  signal: NodeJS.Signals | null;
  stdout: string;
  stderr: string;
};

export function runCommand(
  command: string,
  { args = [], cwd }: CommandOptions = {},
): Promise<CommandResult> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { cwd });
    let stdout = '';
    let stderr = '';
    child.stdout.setEncoding('utf8').on('data', (d) => (stdout += d));
    child.stderr.setEncoding('utf8').on('data', (d) => (stderr += d));
    child.on('error', reject);
    child.on('close', (code, signal) => {
      resolve({ success: code === 0, code, signal, stdout, stderr });
    });
  });
}

export async function highlightFile(filePath: string): Promise<string> {
  try {
    const { stdout, success } = await runCommand('bat', {
      args: [
        '--color=always',
        '--style=plain',
        filePath,
      ],
    });

    if (!success) {
      // Fallback to plain text if bat fails
      return await readFile(filePath, 'utf8');
    }

    return stdout;
  } catch {
    // Fallback to plain text if bat is not available
    return await readFile(filePath, 'utf8');
  }
}
