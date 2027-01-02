import assert from 'node:assert/strict';
import { once } from 'node:events';
import { createServer } from 'node:http';
import { type AddressInfo, createServer as createSocketServer } from 'node:net';
import type { NetworkInterfaceInfo } from 'node:os';
import { test } from 'node:test';
import { isInTailnet, PhoneEntrance, phoneAddress } from '../phone.ts';

const answering = () => createServer((_, response) => response.end('cockpit'));
const isOpen = (address: string, port: number) =>
  fetch(`http://${address}:${port}`).then(
    (response) => response.ok,
    () => false,
  );

async function freePort(): Promise<number> {
  const server = createSocketServer().listen(0, '127.0.0.1');
  await once(server, 'listening');
  const { port } = server.address() as AddressInfo;
  server.close();
  await once(server, 'close');
  return port;
}

test('AC-46 the factory follows Tailscale on and off', async (context) => {
  const port = await freePort();
  let address: string | undefined;
  const entrance = new PhoneEntrance(
    answering,
    port,
    () => address,
    () => true,
  );
  context.after(() => entrance.close());
  await entrance.update();
  assert.equal(await isOpen('127.0.0.2', port), false);
  address = '127.0.0.2';
  await entrance.update();
  assert.equal(await isOpen('127.0.0.2', port), true);
  address = '127.0.0.3';
  await entrance.update();
  assert.equal(await isOpen('127.0.0.2', port), false);
  assert.equal(await isOpen('127.0.0.3', port), true);
  address = undefined;
  await entrance.update();
  assert.equal(await isOpen('127.0.0.3', port), false);
});

test('AC-17 only devices in the Tailscale network may use the phone entrance', async (context) => {
  const port = await freePort();
  const entrance = new PhoneEntrance(answering, port, () => '127.0.0.2');
  context.after(() => entrance.close());
  await entrance.update();
  assert.equal(await isOpen('127.0.0.2', port), false);
  assert.ok(isInTailnet('100.107.30.81'));
  for (const other of ['172.17.0.2', '192.168.1.5', '100.128.0.1', '::1', undefined]) {
    assert.equal(isInTailnet(other), false, other);
  }
});

test('a taken address is tried again', async (context) => {
  const other = answering().listen(0, '127.0.0.2');
  await once(other, 'listening');
  const { port } = other.address() as AddressInfo;
  const entrance = new PhoneEntrance(
    () => createServer((_, response) => response.end()),
    port,
    () => '127.0.0.2',
    () => true,
  );
  context.after(() => entrance.close());
  await entrance.update();
  other.close();
  other.closeAllConnections();
  await once(other, 'close');
  await entrance.update();
  assert.equal(await isOpen('127.0.0.2', port), true);
});

test('only a Tailscale interface gives the phone address', () => {
  const at = (address: string) => [{ address } as NetworkInterfaceInfo];
  assert.equal(phoneAddress({ tailscale0: at('100.107.30.81') }), '100.107.30.81');
  assert.equal(phoneAddress({ wwan0: at('100.70.0.1'), eth0: at('192.168.1.5') }), undefined);
  assert.equal(phoneAddress({ tailscale0: at('fd7a:115c:a1e0::1') }), undefined);
});
