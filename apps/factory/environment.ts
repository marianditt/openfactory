import { homedir } from 'node:os';
import { join } from 'node:path';

const state = process.env.XDG_STATE_HOME ?? join(homedir(), '.local', 'state');

/** Everything the factory remembers: runs, their evidence and their copies of the product. */
export const DATA = process.env.OPENFACTORY_DATA ?? join(state, 'openfactory');

// Only this machine can connect. Agents' containers and the network cannot.
export const HOST = '127.0.0.1';
export const PORT = Number(process.env.PORT ?? 4100);
export const ADDRESS = `http://${HOST}:${PORT}`;
