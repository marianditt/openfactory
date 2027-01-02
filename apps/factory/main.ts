import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { Engine } from './engine.ts';
import { ADDRESS, DATA, HOST, PORT } from './environment.ts';
import { PhoneEntrance } from './phone.ts';
import { removeLeftovers } from './sandbox.ts';
import { createFactoryServer } from './server.ts';
import { Store } from './store.ts';
import { ContainerWorkshop } from './workshop.ts';

const PRODUCT = 'marianditt/openfactory';
const PHONE_CHECK = 10 * 1000;
const LIMITS = { deadline: 30 * 60 * 1000, grace: 30 * 1000 };
mkdirSync(DATA, { recursive: true, mode: 0o700 });

const workshop = new ContainerWorkshop(DATA, PRODUCT);
const store = new Store(join(DATA, 'factory.db'));
const engine = new Engine(store, workshop, LIMITS);
const createServer = () =>
  createFactoryServer(store, engine, (run, step) => workshop.stepFolder(run, step));
const phone = new PhoneEntrance(createServer, PORT);

// The port is the lock: a second factory fails here, before it touches any run.
createServer().listen(PORT, HOST, async () => {
  console.log(`OpenFactory: ${ADDRESS}`);
  await phone.update();
  setInterval(() => phone.update(), PHONE_CHECK);
  await removeLeftovers();
  await engine.start();
});
