import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { Engine } from './engine.ts';
import { ADDRESS, DATA, HOST, PORT } from './environment.ts';
import { removeLeftovers } from './sandbox.ts';
import { createFactoryServer } from './server.ts';
import { Store } from './store.ts';
import { ContainerWorkshop } from './workshop.ts';

const PRODUCT = 'marianditt/openfactory';
const LIMITS = { deadline: 30 * 60 * 1000, grace: 30 * 1000 };
mkdirSync(DATA, { recursive: true, mode: 0o700 });

const workshop = new ContainerWorkshop(DATA, PRODUCT);
const store = new Store(join(DATA, 'factory.db'));
const engine = new Engine(store, workshop, LIMITS);
const server = createFactoryServer(store, engine, (run, step) => workshop.stepFolder(run, step));

// The port is the lock: a second factory fails here, before it touches any run.
server.listen(PORT, HOST, async () => {
  console.log(`OpenFactory: ${ADDRESS}`);
  await removeLeftovers();
  await engine.start();
});
