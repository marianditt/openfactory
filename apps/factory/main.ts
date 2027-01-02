import { mkdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { Engine } from './engine.ts';
import { removeLeftovers } from './sandbox.ts';
import { createFactoryServer } from './server.ts';
import { Store } from './store.ts';
import { ContainerWorkshop } from './workshop.ts';

const PRODUCT = 'marianditt/openfactory';
const LIMITS = { deadline: 30 * 60 * 1000, grace: 30 * 1000 };
// Only this machine can connect. Agents' containers and the network cannot.
const HOST = '127.0.0.1';
const PORT = Number(process.env.PORT ?? 4100);

const state = process.env.XDG_STATE_HOME ?? join(homedir(), '.local', 'state');
const data = process.env.OPENFACTORY_DATA ?? join(state, 'openfactory');
mkdirSync(data, { recursive: true, mode: 0o700 });

const workshop = new ContainerWorkshop(data, PRODUCT);
const store = new Store(join(data, 'factory.db'));
const engine = new Engine(store, workshop, LIMITS);
const server = createFactoryServer(store, engine, (run, step) => workshop.stepFolder(run, step));

// The port is the lock: a second factory fails here, before it touches any run.
server.listen(PORT, HOST, async () => {
  console.log(`OpenFactory: http://${HOST}:${PORT}`);
  await removeLeftovers();
  await engine.start();
});
