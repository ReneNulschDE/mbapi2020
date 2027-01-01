# "Mercedes-Benz" custom component

![HassFest tests](https://github.com/renenulschde/mbapi2020/workflows/Validate%20with%20hassfest/badge.svg) ![Validate with HACS](https://github.com/ReneNulschDE/mbapi2020/workflows/Validate%20with%20HACS/badge.svg) ![](https://img.shields.io/github/downloads/renenulschde/mbapi2020/total) ![](https://img.shields.io/github/downloads/renenulschde/mbapi2020/latest/total)

Mercedes-Benz platform as a Custom Component for Home Assistant.

IMPORTANT:

- Please login once into the Mercedes-Benz IOS or Android app before you install this component. (For North America, the app name is Mercedes Me Connect)

- Tested Countries: AT, AU, BE, CA, CH, CN, DE, DK, ES, FI, FR, IN, IT, IR, NL, NO, NZ, PT, RO, SE, TH, UK, US

- North America: For Cars built 2019 or newer only
- Thailand, India: Please use the region "Europe".
- Mexico, Brazil,...: Please use the region "APAC"
- Discussions, Feature Requests via [HA-Community Forum](https://community.home-assistant.io/t/mercedes-me-component/41911)

### Disclaimer

This is an unofficial community project. It is not affiliated with, endorsed by or supported by Mercedes-Benz AG or any of its subsidiaries. "Mercedes-Benz" and "Mercedes me" are trademarks of their respective owners.

- The integration relies on an API that is not public and not documented. It can change or stop working at any time.
- Mercedes-Benz has not reviewed or approved this integration. Whether its use complies with the Mercedes-Benz terms of use is your own responsibility.
- Do not contact Mercedes-Benz support about this integration. They will not help you with it.
- The software is provided for educational and research purposes, without warranty of any kind (see [LICENSE](LICENSE)). You use it at your own risk, including the risk of a blocked account.

### Installation

- **Home Assistant 2026.11 or newer:** Go to **Settings** > **Marketplace**, search for "MercedesME 2020", open it and select **Install**. The Marketplace is built into Home Assistant and replaces HACS. [How to use the Marketplace?](https://www.home-assistant.io/integrations/marketplace/)
- **Home Assistant 2026.10 or older:** Install HACS (Home Assistant Community Store) and select "MercedesME 2020" from the Integrations catalog. [How to install HACS?](https://hacs.xyz/docs/use/)
- **Manual installation:** Download the folder custom_components/mbapi2020 and copy it into the custom_components folder of your Home Assistant config folder. [How to install a custom component?](https://www.google.com/search?q=how+to+install+custom+components+home+assistant)
- Restart HA after the installation. The Marketplace tells you if a restart is needed.
- Make sure that you refresh your browser window too
- If the setup page does not open on its own, use the "Add Integration" in Home Assistant, Settings, Devices & Services and select "MercedesME 2020".
- Enter your Mercedes-Benz account credentials (username/password) in the integration setup

**Important Notes:**
- if MFA is enabled on your Mercedes-Benz account, authentication will fail. You must disable MFA or use a separate account without MFA.

---

### Optional configuration values

See Options dialog in the Integration under Home-Assistant/Configuration/Integration.

```
Excluded Cars: comma-separated list of VINs.
PIN: Security PIN to execute special services. Please use your MB mobile app to setup
Disable Capability Check: By default the component checks the capabilities of a car. Active this option to disable the capability check. (For North America)
Report new data of the car: Show a repair message when a car sends data this integration does not know yet (off by default, see "Report New Data" below)
Debug Save Messages: Enable this option to save all relevant received message into the messages folder of the component
Daily websocket pause: Pause the websocket once a day for 7 h 05 min (on by default for China, see below)
Start of the daily websocket pause: Local hour the pause is built around; it starts one minute earlier (default 00:00)
```

#### Daily websocket pause (HTTP 429)

MB blocks the websocket of a session with HTTP 429 once that session has opened websocket connections in 18 different hours (UTC). Neither the number of connections nor the time a connection stays open matters, and REST calls and token refreshes do not count. A pause of at least 6 hours without any websocket connection resets the count.

In Europe, North America and APAC the integration lifts a block right away with a new login. In China a login needs a captcha and an SMS code, so the integration pauses the websocket once a day instead:

- The pause lasts 7 h 05 min and starts one minute before the selected hour (default: 23:59 to 07:04 local time). That leaves at most 17 hours with connections per day.
- During the pause there are no live updates and no commands. The data is refreshed over REST every 3 minutes, and the sensor "Data Mode" shows `pull` and the end of the pause (`ws_pause_until`).
- The pause can be switched on for other regions too, or off for China, in the options dialog.
- It is not known yet whether the official MB app counts towards the same limit. Using a separate account for Home Assistant (see above) avoids the question.

## Available components

Depends on your own car or purchased Mercedes-Benz licenses.

### Binary Sensors

- warningwashwater

- warningcoolantlevellow

- warningbrakefluid

- warningenginelight

  ```
  attributes:
  warningbrakefluid, warningwashwater, warningcoolantlevellow, warninglowbattery
  ```

- parkbrakestatus

  ```
  attributes:
  preWarningBrakeLiningWear
  ```

- Theft alarm active (theftalarmactive): on while the alarm goes off, which can be a few seconds only

- theftsystemarmed

  ```
  attributes:
  lastParkEvent, lastTheftWarning, lastTheftWarningReason, parkEventLevel, parkEventSensorStatus, parkEventType, theftAlarmActive, towProtectionSensorStatus
  ```

- tirewarninglamp

  ```
  attributes:
  tireMarkerFrontRight, tireMarkerFrontLeft,tireMarkerRearLeft, tireMarkerRearRight, tirewarningsrdk, tirewarningsprw, tireTemperatureRearLeft, tireTemperatureFrontRight,
  tireTemperatureRearRight, tireTemperatureFrontLeft
  ```

- windowsClosed

  ```
  attributes:
  windowstatusrearleft, windowstatusrearright, windowstatusfrontright, windowstatusfrontleft
  ```

- remoteStartActive

- engineState

- chargeFlapACStatus

- Preclimate Status (Preconditioning)

  ```
  attributes:
  precondState, precondActive, precondError, precondNow, precondNowError, precondDuration, precondatdeparture, precondAtDepartureDisable, precondSeatFrontLeft, precondSeatFrontRight, precondSeatRearLeft, precondSeatRearRight, temperature_points_frontLeft, temperature_points_frontRight, temperature_points_rearLeft, temperature_points_rearRight,

  ```

- wiperHealth

  ```
  attributes:
  wiperLifetimeExceeded
  ```

- Vehicle online

  Off while the car has no connection to the MB-server (an underground garage, for example). The other entities then keep the last values the car sent.

- HV battery overheating warning

  ```
  attributes:
  hvBatteryThermalPropagationEvent (0 = no warning, 1 = warning level 1, 2 = warning level 2)
  ```

### Buttons

- Flash light
- Sound horn
- Preclimate start
- Preclimate stop
- Stop theft alarm (see the service `theft_alarm_stop`)
- Take exterior picture, Take interior picture (see the services `exterior_monitoring_take_picture` and `interior_monitoring_take_picture`)

### Covers

- Windows, Window front left, Window front right, Window rear left, Window rear right
- Sunroof blind front, Sunroof blind rear, Window blind rear, Window blind rear left, Window blind rear right

  Only for blinds the car has and can move. No PIN required. The car does not report a position in percent: a blind that is neither completely open nor completely closed shows 50 %.

  Note: the car switches off the interior protection of the theft alarm while a blind is moving, and switches it on again afterwards.

### Device Tracker

```
attributes:
positionHeading
```

### Locks

- lock

  PIN setup in MB App is required. If the pin is not set in the integration options then the lock asks for the PIN.

### Sensors

- lock

  ```
  attributes:
  decklidstatus, doorStatusOverall, doorLockStatusOverall, doorlockstatusgas, doorlockstatusvehicle, doorlockstatusfrontleft,doorlockstatusfrontright, doorlockstatusrearright, doorlockstatusrearleft, doorlockstatusdecklid, doorstatusrearleft, doorstatusfrontright, doorstatusrearright, doorstatusfrontleft, rooftopstatus, sunroofstatus, engineHoodStatus
  ```

  Internal value: doorlockstatusvehicle

  Values:
  0: vehicle unlocked
  1: vehicle internal locked
  2: vehicle external locked
  3: vehicle selective unlocked

- Fuel Level (%)

  ```
  attributes:
  tankLevelAdBlue
  ```

- Geofencing Violation

  ```
  attributes:
  Last_event_zone
  ```

  Values:
  ENTER
  LEAVE

- odometer

  ```
  attributes:
  distanceReset, distanceStart, averageSpeedReset, averageSpeedStart, distanceZEReset, drivenTimeReset, drivenTimeStart, ecoscoretotal, ecoscorefreewhl, ecoscorebonusrange, ecoscoreconst, ecoscoreaccel, gasconsumptionstart, gasconsumptionreset, gasTankRange, gasTankLevel, liquidconsumptionstart, liquidconsumptionreset, liquidRangeSkipIndication, rangeliquid, serviceintervaldays, tanklevelpercent, tankReserveLamp, batteryState, tankLevelAdBlue
  ```

- Oil Level (%)

- Range Electric

  ```
  attributes:
  chargingstatus, distanceElectricalReset, distanceElectricalStart, ecoElectricBatteryTemperature, endofchargetime, maxrange, selectedChargeProgram, precondActive [DEPRECATED], precondNow [DEPRECATED], precondDuration [DEPRECATED]

  ```

- Electric consumption start

- Electric consumption reset

- Driven time zero-emission start, Driven time zero-emission reset (minutes, only cars that report it, such as plug-in hybrids)

- Charging power

- Charging Power Limit

  ```
  attributes:
  chargingPowerRestriction
  ```

- Starter Battery State

  ```
  Internal Name: starterBatteryState

  Values     Description_short     Description_long
  "0"        "green"               "Vehicle ok"
  "1"        "yellow"              "Battery partly charged"
  "2"        "red"                 "Vehicle not available"
  "3"        "serviceDisabled"     "Remote service disabled"
  "4"        "vehicleNotAvalable"  "Vehicle no longer available"
  ```

- tirepressureRearLeft

- tirepressureRearRight

- tirepressureFrontRight

- tirepressureFrontLeft

- State of Charge (soc)

  ```
  Internal Name: soc

  State of charge (SoC) is the level of charge of an electric battery relative to its capacity. The units of SoC are percentage points (0% = empty; 100% = full).

  attributes:
  maxSocLowerLimit, maxSoc

  ```

- Ignition state

  ```
  Internal Name: ignitionstate

  Values     Description_short     Description_long
  "0"        "lock"                "Ignition lock"
  "1"        "off"                 "Ignition off"
  "2"        "accessory"           "Ignition accessory"
  "4"        "on"                  "Ignition on"
  "5"        "start"               "Ignition start"
  ```

- Aux Heat Status

  ```
  Internal Name: auxheatstatus

  Values    Description
  "0"       inactive
  "1"       normal heating
  "2"       normal ventilation
  "3"       manual heating
  "4"       post heating
  "5"       post ventilation
  "6"       auto heating

  attributes:
  auxheattime1, auxheattime2, auxheattime3, auxheattimeselection, auxheatActive, auxheatwarnings, auxheattime2, temperature_points_frontLeft, temperature_points_frontRight

  ```

- Departure Time

  ```
  Internal Name: departuretime

  Planned departure time to initiate preclimate functions

  attributes:
  departureTimeWeekday

  ```

- Charging sessions

  Three sensors built from the list of finished charging sessions that Mercedes keeps for
  the account (the one the app shows under charging history). They are created once the
  list contains a session for the car.

  ```
  Internal Names: charging_last_session, charging_energy_total, charging_cost_total
  ```

  - Last charging session - the end of the most recent session. Start, end, energy, cost,
    currency, type (`PRIVATE_HOME`, `PUBLIC`) and location are attributes. The address is
    only given for public chargers. The attribute `sessions` lists every session that is
    currently read (this month and the one before), oldest first, with the same fields.
    Mercedes may list a session late, behind a newer one; such a session never becomes the
    last one and only shows up in this list. The list is not written to the recorder.
  - Charging energy total - counter in kWh over all sessions since the sensor was created
  - Charging cost total - the same for the price, in the currency Mercedes reports

  The two counters never reset. Use a
  [utility meter](https://www.home-assistant.io/integrations/utility_meter/) helper on them
  to get the energy or the cost per day, month or year.

  Things to know:

  - A session is counted when Mercedes lists it, which is after it has ended, and as one
    block. Monthly and yearly values are right, an hourly graph is not.
  - The price of a session at home is calculated by Mercedes from the tariff stored in the
    app. It is an estimate, not a bill.
  - The list is read once per hour.
  - With more than one car in the account, a session is assigned to a car through a second
    list that only covers home charging of roughly the last 30 days. A session that cannot
    be assigned is not counted. This case is untested, feedback is welcome.

- Battery preconditioning

  ```
  Internal Name: hvbatteryprecondstate

  What the car does to bring the HV battery to the temperature for fast charging:
  inactive, heating_active, heating_successful, heating_not_sufficient, heating_recommendation
  and the same for cooling
  ```

- Battery preconditioning time remaining (minutes)

  Internal Name: hvbatteryprecondduration

- Remote start temperature (°C or °F, as set in the car)

- Sunroof blind status front, Sunroof blind status rear (sunroofstatusfrontblind, sunroofstatusrearblind)

  ```
  Values: intermediate, completely_opened, completely_closed, opening, closing
  ```

- Window blind status rear, Window blind status rear left, Window blind status rear right (windowstatusrearblind, windowstatusrearleftblind, windowstatusrearrightblind)

  ```
  Values: intermediate, completely_opened, completely_closed
  ```

- Last theft warning (time, unknown without a warning so far)

- Last theft warning reason

  ```
  Values: no_alarm, basis_alarm, door_front_left, door_front_right, door_rear_left, door_rear_right, hood, decklid, common_alm_in, panic, glovebox, centerbox, rearbox, flip_window, sensor_vta, its, its_slv, tps, siren, hold_com, remote, ext_its_1, ext_its_2, ext_its_3, ext_its_4, child_presence_1, child_presence_2, central_locking, ambiguous
  ```

- Tow protection

  ```
  Internal Name: towprotectionsensorstatus

  Values: not_active_but_selected, not_active_not_selected, active, processing
  ```

- Theft alarm inactive reason (diagnostic)

  ```
  Internal Name: vehicletheftalarminactivereason

  Why the theft alarm does not work, as the car reports it.
  Values: no_error, siren_com, siren_bat, sensor
  ```

- Exterior monitoring status

  ```
  Values: idle, wake_up, request_submitted, recording, announce, uploading, completed, ae_request_denied, ae_incapable, ae_overruled, ae_play_protection_active, ae_precondition_missing
  ```

- Exterior monitoring last event (time, unknown until the first event)

- Interior monitoring status

  ```
  Values: idle, wake_up, recording, picture_taken, announce, uploading, completed, camera_broken, pipeline_error, memory_full, privacy_mode_active, picture_taking_disabled, active_burstmode, picture_taking_interrupted
  ```

- Interior monitoring last event (time, unknown until the first event)

- Battery preconditioning availability (diagnostic)

  ```
  Internal Name: hvbatteryprecondavailability

  Whether the car can precondition the HV battery, with the reason if it can't:
  not_available, fully_available,
  temporarily_not_available_low_soc, temporarily_not_available_mechatronics, temporarily_not_available_battery_temperature
  and the same three with limited_available
  ```

- Battery preconditioning request (diagnostic)

  ```
  Internal Name: hvbatteryprecondrequeststate

  The answer of the car to the last request to precondition the HV battery. It stays until the next request:
  ok, unspecified_error, conditioning_not_necessary, time_not_sufficient, battery_level_low
  ```

- Battery health (diagnostic)

  ```
  Internal Name: batteryhealth

  The rating of the battery by Mercedes-Benz, or the reason why there is none. Only for cars that send it:
  green, yellow, red, issue_with_data_evaluation, no_evaluation_possible, battery_changed, cannot_be_calculated,
  no_mb_original_battery, technical_limitation_from_vehicle, general_technical_error, general_process_error
  ```

- Battery state of health (%)

  Internal Name: hvbatterystateofhealth

- Days until service, Distance until service

  ```
  Internal Names: serviceintervaldays, serviceintervaldistance
  ```

  The car only sends a value for one of the two at a time. The other sensor is `unknown` meanwhile, and a car can switch between them.

- Range gained since start of charging

  Internal Name: gainedrange

- Charging error

  ```
  Internal Name: chargingerrordetails

  The state is the number the car sends, the frontend shows its text. The most common values:
  "0"       no error
  "14"      no information
  ```

- Smart Charging

  Four sensors for cars whose charging is managed by a provider. A car without that
  setup never sends the data, and the sensors are then not created at all.

  ```
  Internal Names: smartcharginglocation, smartchargingstation, smartchargingstrategy, smartchargingerror
  ```

  - Smart Charging Location - the charging location the car reports, e.g. `Home`
  - Smart Charging Station - the charging station at that location
  - Smart Charging Strategy - the charging strategy in use, e.g. `immediate`.
    Free text set by the backend, so other values can appear at any time.
  - Smart Charging Error - the most severe error the car currently reports, `unknown` when there is none

  ```
  Values of Smart Charging Error:
  UNKNOWN_CODE
  UNAVAILABLE_WITHOUT_OPTIMIZATION
  UNAVAILABLE_DIRECT_CHARGING_MODE
  UNAVAILABLE_MISSING_VEHICLE_CONNECTION

  attributes:
  smartChargingErrorList
  ```

  The car can report more than one error at once. The state names the most severe of them -
  `MAJOR_ERROR` before `MINOR_ERROR` before `WARNING` - while `smartChargingErrorList` keeps all
  of them with their severity:

  ```yaml
  smartChargingErrorList:
    - code: UNAVAILABLE_MISSING_VEHICLE_CONNECTION
      severity: MAJOR_ERROR
    - code: UNAVAILABLE_WITHOUT_OPTIMIZATION
      severity: WARNING
  ```

### Diagnostics Report

Download it under Settings → Devices & services → MercedesME 2020 → three-dot menu → Download diagnostics. Besides the data of the cars, `events` holds the last 100 events of each kind since the last start of Home Assistant. Repeated events are listed once, with their number and last time:

- `connection`: websocket connected or closed with the reason, ignition and online state of the car
- `rest`: failed requests with the status code
- `token`: token refreshes, failed login requests
- `commands`: commands sent and the state the car reported

The events contain no positions and no response texts, VINs are masked.

`services` of a car lists the Mercedes me services with their status and the end of the license. The list is loaded at the start of the integration, after that only the status is updated when Mercedes reports it. The names are in German, a service that was not in the list has none. An inactive or expired service can be the reason why a value or a command is missing.

### Report New Data

Off by default, switch on the option "Report new data of the car". When a car then sends a field or a value this integration does not know yet, a message appears under Settings → System → Repairs. It shows a report with the new data, the type and the software of the car, and a link that opens it as a pre-filled GitHub issue. Nothing is sent automatically. VIN, license plate, location, times and long numbers are hidden as far as they can be recognized, but check the content before you submit it: GitHub issues are public. Reported or ignored data does not come back.

### Diagnostic Sensors

[Diagnostic sensors](https://www.home-assistant.io/blog/2021/11/03/release-202111/#entity-categorization) are hidden by default, check the devices page to see the current values

- Car

  ```
  attributes:
  full_update_messages_received, partital_update_messages_received, last_message_received
  ```

- Last Command Type, Last Command State, Last Command Error Code, Last Command Error Message

  The last command that was sent to the car, e.g. `doorslock`, and how far it got: `finished` or `failed` at the end. Code and message are only set if the command failed. The message explains the code in English, it is unknown for a code without an explanation. All four are unknown until the first command after a start of Home Assistant.

- RCP_Features

  Sensor shows true if extended configuration like interior lighting is available. This feature requires a reauthentication in case you used a version <0.6 before (We need some more permissions...). Shows False in case reauthentication has not happened or the feature is not available for your car.

  ```
  attributes:
  rcp_supported_settings (List of all remote configuration options, I'll implement them step by step as services or buttons)
  ```

- Vehicle Connection

  State of the data connection between the car and the Mercedes backend (Connected, Reconnected, Disconnected, Unplanned disconnect). The car disconnects in a planned way when it is parked. "Unplanned disconnect" means the car lost the connection unexpectedly: until it connects again, values such as state of charge, range or odometer can be outdated, also in the REST data.

  ```
  attributes:
  vehicleDataConnectionState
  ```

### Services

Some services require that the security PIN is created in your mobile Android/IOS app. Please store the pin to the options-dialog of the integration

- refresh_access_token:
  Refresh the API access token

- auxheat_start:
  Start the auxiliary heating of a car defined by a vin.

- auxheat_stop:
  Stop the auxiliary heating of a car defined by a vin.

- battery_max_soc_configure:
  Configure the maximum value for the state of charge of the HV battery of a car defined by a vin. If no charge program is given, the program the car is currently running is configured.

- charge_coupler_stop:
  Stop the running charging session and release the charge coupler of a car defined by a vin. PIN required.

- doors_unlock:
  Unlock a car defined by a vin. PIN required.

- doors_lock:
  Lock a car defined by a vin.

- engine_start:
  Start the engine of a car defined by a vin. PIN required.

- engine_stop:
  Stop the engine of a car defined by a vin.

- exterior_monitoring_take_picture, interior_monitoring_take_picture:
  Take a picture of the surroundings or of the interior of a car defined by a vin. No PIN required.

  - Without the option *Show the pictures of the car* the picture itself is only available in the Mercedes-Benz app. With it, the image entities *Interior picture* and *Exterior picture front*, *right*, *rear* and *left* show it, but then it is not readable in the app and replaces the previous one there: the car can only encrypt its pictures for one device. The integration puts its own key in place for the picture and the key of the phone back afterwards, which takes about a minute. Do not open the snapshots in the app during that time. The sensors Exterior/Interior monitoring status and last event show the progress.
  - The digital package Mercedes-Benz GUARD 360° (name in Germany) has to be booked. It contains the Mercedes me services 882 (interior) and 883 (exterior), the diagnostics report lists them under `services`. Without them there are no buttons and the command is refused.
  - Mercedes allows one picture every 5 minutes and two per hour. The integration refuses an earlier one and names the next possible time. It counts exterior and interior pictures separately, and does not know about pictures requested in the app or before the last start.
  - The app only allows a picture while the ignition is off, the car is locked with all doors closed, and the 12 V battery is not low. The integration does not check this. If the car refuses the command, Last Command Error Message shows the reason, for an interior picture possibly only Interior monitoring status.

- preconditioning_configure_seats:
  Configure which seats should be preconditioned of a car defined by a vin.

- preheat_start:
  Start the preheating of a zero emission car defined by a vin.

- preheat_start_departure_time:
  Start the preheating of a zero emission car defined by a vin and the departure time in minutes since midnight

- preheat_stop:
  Stop the preheating of a zero emission car defined by a vin.

- preheat_stop_departure_time:
  Disable scheduled departure preconditioning of a zero emission car defined by a vin.

- preconditioning_configure:
  Configure the departure time preconditioning mode (disabled, single, or weekly) of a zero emission car defined by a vin.

- send_route:
  Send a route to a car defined by a vin.

- sigpos_start:
  Start light and/or acoustic signaling of a car defined by a vin. The optional `sigpos_type` selects the
  mode (0=LIGHT_ONLY, 1=HORN_ONLY, 2=LIGHT_AND_HORN, 3=PANIC_ALARM), `sigpos_duration` the duration in
  seconds. Which modes a car accepts is reported by the SIGPOS_TYPE command capability - most cars support
  only a subset.

- refresh_vehicle_status:
  Debug service: ask the MB-server for the current status of a car defined by a vin, like pull to refresh in the app.
  Without a vin it does so for all cars of all accounts, one after the other per account.

  - The result is written to the log with the level info, together with the time of the position, the odometer and the state of charge before and after.
  - It fails if the server reports a failure or does not answer within 10 seconds. The next request is possible after 60 seconds.
  - It is not known yet whether it wakes up the car, so do not call it regularly.

- sunroof_open:
  Open the sunroof of a car defined by a vin. PIN required.

- sunroof_tilt:
  Tilt the sunroof of a car defined by a vin. PIN required.

- sunroof_close:
  Close the sunroof of a car defined by a vin.

- temperature_configure:
  Configure the target preconditioning/auxheat temperatures for zones in a car defined by a VIN.

- theft_alarm_stop:
  Stop the active theft alarm of a car defined by a vin. No PIN required.

  - The integration does not check whether an alarm is active, as `Theft alarm active` can lag behind while the connection to the MB-server is paused.
  - It does not disarm the alarm system, `Theft system armed` shows whether it is still armed.
  - The car can refuse the command, for example because of the ignition or a low battery. Last Command Error Message then shows the reason.

- week_profile_configure:
  Add, change or delete one entry of the weekly departure profile of a car defined by a vin. `operation` is
  `add`, `update` or `delete`. `add` takes no `identifier` - the car assigns one - and needs a `time`;
  `update` and `delete` need the `identifier` of the entry as the `Active weekly profile` sensor lists it.
  The car replaces its whole profile on every call, so the entries that are not named are re-sent
  unchanged - which also means the service needs a full update of the profile first and refuses the call
  until it has one. Which options a car accepts differs by model: only some accept `charging`, `precond`
  and `battery_precond` per entry or a `schedule_type` other than `no_selection`, and the call is rejected
  with an explanation when the car does not.

- windows_close:
  Close the windows of a car defined by a vin.

- windows_move
  Move the windows to a given position. PIN required.

- windows_open:
  Open the windows of a car defined by a vin. PIN required.

### Switches

- AuxHeat - Start/Stop the auxiliary heating of the car
- Preclimate - Start/Stop the preclimate function of the car

### Logging

Set the logging to debug with the following settings in case of problems.

```
logger:
  default: warn
  logs:
    custom_components.mbapi2020: debug
```

### Open Items

- Find a maintainer

### Useful links

- [Forum post](https://community.home-assistant.io/t/mercedes-me-component/41911/520)

## Custom Lovelace Card

Enhance your experience with this integration by using [VEHICLE INFO CARD](https://github.com/ngocjohn/vehicle-info-card). This card is designed to work seamlessly with the integration, providing a beautiful and intuitive interface to display the data in your Home Assistant dashboard.

### Key Features

- **Seamless Integration**: Automatically pulls in data from the integration.
- **Customizable**: Easily modify the card’s appearance to fit your theme.
- **Interactive**: Includes controls to interact with the data directly from your dashboard.
- **Multilingual Support**: The card includes various translations, making it accessible in multiple languages.

[Check out the Custom Lovelace Card](https://github.com/ngocjohn/vehicle-info-card) for more details and installation instructions.

## EV Logbook
[EV Logbook](https://github.com/david40i9/ha-mercedes-ev-logbook) is a separate integration that turns this integration's sensors into a driving and charging logbook kept in Home Assistant: every trip with its route, distance and energy, what the car lost while parked, and every charge with its cost. Trips can be labelled Business, Commute or Personal and exported for mileage claims.

It finds the car's sensors from this integration by itself (odometer, battery, position, charging, plug status), and with 0.46.1 or newer it uses the Last charging session sensor to put Mercedes' real price and the station's name on public charges. Install it from HACS or the Marketplace.
