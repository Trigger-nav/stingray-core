# Pre-Install Survey — pilot logging kit

One visit, ~2 hours, with the ETO or chief engineer. Goal: everything ordered and answered before install day, so install day is one day.

## Vessel particulars
- [ ] Name, LOA/LWL, beam, draft, build year/yard, gross tonnage
- [ ] Displacement (loaded/light if known); stability book access for hull particulars
- [ ] Engines: make/model, MCR, ECU type (electronic vs mechanical), year
- [ ] Generators: count, make, typical running pattern
- [ ] Fuel system: tank layout, day-tank arrangement, transfer pump usage, existing flowmeters (make/location if any)

## Data buses
- [ ] NMEA 2000 backbone: location, spare drop availability, existing load (device count)
- [ ] NMEA 0183 talkers if no N2K (GPS, log, gyro, anemometer)
- [ ] Engine data path: J1939 CAN available? Or via monitoring system only?
- [ ] Monitoring/alarm system: vendor (Böning / Praxis / other), model, data-export capability (Modbus TCP? OPC UA?)
- [ ] Confirm on the bus (record PGNs seen): position/SOG/COG, heading, STW, wind, **engine fuel rate (PGN 127489)**, tank levels (127505), attitude (127257)

## Bridge PC (MVP deployment target)
- [ ] Make/OS/version, spare USB port, admin rights available (who holds them?)
- [ ] Power/sleep policy — can it be set to never sleep while under way?
- [ ] Antivirus/IT policy that could block an installed service
- [ ] Gateway route — preferred: Ethernet drop near an N2K backbone spur for YDEN-02 (bus-powered; confirm switch port + any VLAN segregation between nav LAN and crew LAN)
- [ ] Fallback: USB routing from PC to a backbone drop for Actisense NGT-1/NGX-1 (cable run, driver policy)

## Connectivity & power
- [ ] Ship LAN access point near install location; Starlink/VSAT bandwidth policy; guest vs crew network segregation
- [ ] 12/24V DC supply at install location, breaker availability
- [ ] Physical mounting location (dry, ventilated, accessible; near backbone drop)

## People & process
- [ ] Captain and chief engineer briefed; management company contact
- [ ] Owner consent / data agreement status
- [ ] Insurance notification done (H&M/P&I broker aware of equipment install)
- [ ] Season plan: expected cruising area, passage frequency, yard periods
- [ ] **Historical data ask (see roadmap note):** electronic logbook exports, monitoring-system history dumps, noon reports, bunker records for the past 1–2 seasons — anything retrievable now shortcuts the twin's cold start

## Commissioning-day bus inventory (tickets E1/E1b — record off the live bus, not from drawings)
- [ ] **Engine instances, as actually transmitted**: read each engine's PGN 127488/127489 `instance` number off the bus and record it in the vessel config. Installer-configured; do not assume 0/1, do not assume contiguous.
- [ ] **Instance → role mapping**: mark each recorded instance as propulsion or generator. Gensets commonly transmit the same engine PGNs; the propulsion set is what fit-bound fuel aggregation (`expected_instances`) uses — genset burn counts in total-fuel reporting, never in propulsion fitting.
- [ ] **Position/COG sender inventory**: note every source address observed transmitting 129025/129026 and which physical device it is (primary GPS, secondary, autopilot). Addresses can change at bus restart — this inventory seeds ticket 1.3's source-selection policy; the store records all senders regardless.

## Output of the survey
Sensor-tier classification (A: flowmeters / B: engine fuel rate + tanks / C: manual), parts list for install day, agreed mounting/cabling plan, commissioning checklist owner.
