## Unreleased — a started Gateway is no longer mistaken for a changed one

- On this server Docker rewrites a container's unused `OomKillDisable` default from "false" to "not set" when it starts. The start tool read that as a changed configuration and stopped the Gateway; it now treats the two as the same. Any other change still stops it.
- The firewall receipt can be redrafted for a recreated Gateway container (`--rebind-gateway`) without reinstalling the firewall rules. The draft approves nothing, and publishing it repeats every live check.
- The cutover notes now record that the Gateway needs IBKR's address in the holder's hosts file, because the private network blocks address lookups.
