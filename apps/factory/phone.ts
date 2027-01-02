import { once } from 'node:events';
import type { Server } from 'node:http';
import { BlockList, type Socket } from 'node:net';
import { type NetworkInterfaceInfo, networkInterfaces } from 'node:os';

const TAILNET = new BlockList();
TAILNET.addSubnet('100.64.0.0', 10);

/** Whether an address belongs to a device in the Tailscale network. */
export const isInTailnet = (address = ''): boolean => TAILNET.check(address);

/** This machine's address in the Tailscale network, if it is connected. */
export function phoneAddress(
  interfaces: NodeJS.Dict<NetworkInterfaceInfo[]> = networkInterfaces(),
): string | undefined {
  // Mobile providers use the same address range, so the address alone proves nothing.
  return Object.entries(interfaces)
    .filter(([name]) => name.startsWith('tailscale'))
    .flatMap(([, addresses]) => addresses ?? [])
    .find(({ address }) => isInTailnet(address))?.address;
}

/** The factory's second entrance, for the Product Owner's phone. It follows Tailscale on and off. */
export class PhoneEntrance {
  readonly #create: () => Server;
  readonly #port: number;
  readonly #find: () => string | undefined;
  readonly #mayEnter: (address?: string) => boolean;
  #server: Server | undefined;
  #address: string | undefined;
  #reported = '';

  constructor(
    create: () => Server,
    port: number,
    find: () => string | undefined = phoneAddress,
    mayEnter: (address?: string) => boolean = isInTailnet,
  ) {
    this.#create = create;
    this.#port = port;
    this.#find = find;
    this.#mayEnter = mayEnter;
  }

  /** Opens, moves or closes the entrance, whatever the current address requires. */
  async update(): Promise<void> {
    const address = this.#find();
    if (address === this.#address) return;
    this.close();
    if (!address) return;
    const server = this.#create();
    // Agents' containers reach this address too, but they come from their own network.
    server.on('connection', (socket: Socket) => {
      if (!this.#mayEnter(socket.remoteAddress)) socket.destroy();
    });
    try {
      server.listen(this.#port, address);
      await once(server, 'listening');
    } catch (error) {
      this.#report(`The phone cannot connect yet: ${(error as Error).message}`);
      return;
    }
    this.#server = server;
    this.#address = address;
    this.#report(`On the phone: http://${address}:${this.#port}`);
  }

  close(): void {
    this.#server?.close();
    this.#server?.closeAllConnections();
    this.#server = undefined;
    this.#address = undefined;
  }

  /** Says everything once, because the same attempt is repeated every few seconds. */
  #report(text: string): void {
    if (text !== this.#reported) console.log(text);
    this.#reported = text;
  }
}
