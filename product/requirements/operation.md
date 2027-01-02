# Operation

### AC-40 Start with one command

- **State:** proven
- **Given** an installed factory
- **When** the Product Owner runs `openfactory up`
- **Then** it runs, now and after every restart, and its address is shown

### AC-41 Stop with one command

- **State:** proven
- **Given** a running factory
- **When** the Product Owner runs `openfactory down`
- **Then** the factory and its agents stop

### AC-42 Upgrade with one command

- **State:** proven
- **Given** a newer version of the factory
- **When** the Product Owner runs `openfactory upgrade`
- **Then** the newest version runs and its changes are listed

### AC-43 A failed upgrade is undone

- **State:** proven
- **Given** a newer version that does not start
- **When** the Product Owner runs `openfactory upgrade`
- **Then** the previous version runs again and the failure is reported

### AC-44 Uninstall without losing the record

- **State:** proven
- **Given** an installed factory with runs
- **When** the Product Owner runs `openfactory uninstall`
- **Then** the factory is removed, the runs are kept, and it says how to delete them

### AC-45 Only installed copies are changed

- **State:** proven
- **Given** a copy of the factory that the installer did not create
- **When** it is asked to upgrade or uninstall itself
- **Then** it refuses and changes nothing
