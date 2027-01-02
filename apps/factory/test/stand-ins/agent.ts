/** Plays an agent without any AI: node agent.ts <work> <in> <out>. Its first work is flawed. */
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const [work = '', input = '', output = ''] = process.argv.slice(2);
const prompt = readFileSync(join(input, 'prompt.md'), 'utf8');
const result = join(work, 'greeting.txt');

function answer(): object {
  if (prompt.startsWith('You are the lead engineer')) {
    return { outcome: 'planned', title: 'feat: greet the user', text: 'Write a greeting.' };
  }
  if (prompt.startsWith('You are an expert developer')) {
    const isRepair = prompt.includes('## review (rejected)');
    writeFileSync(result, isRepair ? 'Hello\n' : 'Helo\n');
    return { outcome: 'built', text: isRepair ? 'Corrected the greeting.' : 'Added a greeting.' };
  }
  const isRight = existsSync(result) && readFileSync(result, 'utf8') === 'Hello\n';
  const isShown = readFileSync(join(input, 'changes.diff'), 'utf8').includes('greeting.txt');
  return isRight && isShown
    ? { outcome: 'approved', text: 'The greeting is right.' }
    : { outcome: 'rejected', text: 'The greeting is misspelled.' };
}

writeFileSync(join(output, 'answer.json'), JSON.stringify(answer()));
