# Operation

### AC-40 Start with one command

- **State:** proven
- **Given** an installed factory
- **When** the Product Owner runs `openfactory up`
- **Then** it runs, now and after every restart, and the address for the phone is shown

### AC-41 Stop with one command

- **State:** proven
- **Given** a running factory
- **When** the Product Owner runs `openfactory down`
- **Then** the factory and its agents stop

### AC-42 Upgrade with one command

- **State:** proven
- **Given** a newer version of the factory
- **When** the Product Owner runs `openfactory upgrade`
- **Then** the newest release runs, and its number and changes are shown

### AC-43 A failed upgrade is undone

- **State:** proven
- **Given** a newer version that does not start
- **When** the Product Owner runs `openfactory upgrade`
- **Then** the previous version runs again and the failure is reported

### AC-44 Uninstall without remains

- **State:** proven
- **Given** an installed factory with runs and sign-ins
- **When** the Product Owner runs `openfactory uninstall`
- **Then** everything that the factory put on the machine is gone

### AC-45 Only installed copies are changed

- **State:** proven
- **Given** a copy of the factory that the installer did not create
- **When** it is asked to upgrade or uninstall itself
- **Then** it refuses and changes nothing

### AC-46 The phone needs no configuration

- **State:** proven
- **Given** a running factory
- **When** its machine joins, changes or leaves a Tailscale network
- **Then** the factory is open at the machine's current address in that network, and nowhere else

### AC-47 The version says how much changed

- **State:** proven
- **Given** changes since the last release
- **When** they are released
- **Then** the major number rises if something works differently, the minor number if something is new,
  and otherwise the patch number
