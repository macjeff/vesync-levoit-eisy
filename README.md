# VeSync-Levoit

NEW in 1.1: Now supports UD Mobile and Alexa direct alerts (requires the [Alexa Devices plugin](https://github.com/macjeff/alexa-devices-eisy)).

Shows your VeSync (Levoit / Cosori) devices as eisy nodes and lets programs control the air cleaners and humidifiers.

**Warning, please read:**
- **Unofficial.** VeSync has no public interface for this. The plugin signs in to the VeSync cloud the way the phone app does, through the community pyvesync library (MIT, pinned to 3.5.0, with a small workaround for a logging bug in that release). VeSync can change or block it at any time, and using it may be against VeSync's terms. Readings and commands go through the internet and can lag or fail.
- **Test before you rely on it.** Only air cleaners and humidifiers can be controlled, and they were tested on the models named below. Other models may show up with missing or wrong readings. Do not use it for anything where a failed command would matter.
- **Use a second VeSync account if you can,** so a login problem here cannot affect the account you use on your phone. Share your devices to it from the app.

**Power and Online:** on every device node the main status, which the eisy shows as a dot or on/off state, is **Power** (On/Off). **Online** (Offline/Online) is its own item.

**Air cleaners (tested on Levoit Core 600S class):** readings: power (On/Off), online (Offline/Online), mode (Auto/Manual/Sleep), fan level, filter life %, PM2.5, air quality (Excellent/Good/Moderate/Poor), child lock, display, filter cover (Closed/Open), light detection, auto preference (Default/Efficient/Quiet), auto room size, hours since last update. Commands: On, Off, Set Mode, Set Fan Level (1-4), Display, Child Lock, Light Detection.

**Humidifiers (tested on Levoit Superior 6000S):** readings: power, online, mode (Auto/Sleep/Humidity/Manual), mist level, target humidity, current humidity %, water (Water OK/Water Low), tank lifted, humidity (Normal/High), auto stop and whether its target was reached (Not Reached/Reached), drying mode (Not Drying/Drying) and minutes left, child lock, display, filter life, hours since last update. Commands: On, Off, Set Mode, Set Mist Level (1-9), Set Target Humidity, Display, Child Lock, Auto Stop. While a humidifier is offline, Online shows Offline and its other readings keep their last values (or a start-up value if there was none yet); filter life falls back to the last value VeSync reported.

What the Superior 6000S manual says about its modes: **Humidity** holds the target you set (the unit allows 30 to 60 percent in steps of 5). **Auto** follows the unit's own table, which picks a target from the room temperature, so it does not use your number. **Sleep** runs the fan low with the display off. **Manual** uses the mist level you pick. The unit shuts itself off when the tank is empty or the top is removed.

**Humidifier Settings node:** one node named Humidifier Settings holds what you want the humidifier to do, and keeps it across restarts and reboots:
- **Setpoint** (30 to 60 percent, steps of 5, default 45) and **Mode to keep** (default Humidity). Setting either one also sends it straight to the humidifier when it is online. If it is offline, the choice is saved and used at the next Apply.
- **Keep Running** (On/Off, default On, the node's main status) and **Hold** (Not On Hold/On Hold, default Not On Hold). Hold = On Hold pauses Apply so a deliberate off stays off, and it goes back to Not On Hold by itself after 24 hours. Hold Minutes Left shows the time remaining.
- **Apply to Humidifier** turns the humidifier on, sets the saved mode and setpoint, and turns Auto Stop off. It does nothing while Hold is On Hold or Keep Running is Off, or when the humidifier is offline. To avoid loops it runs at most 3 times in an hour, at least 10 minutes apart. The count for the last hour is shown as Applies In Last Hour.
- The plugin does not decide when to run Apply. A program on the eisy does, for example when the humidifier has been off for 10 minutes.
- If the tank is empty the unit turns itself off and may not start again until it is refilled.

**Status-only devices (read-only, no commands):** the Cosori Rotisserie Toaster Oven (CS130-AO) and the Hydroponic System (SGH-01) show power (On/Off) and online (Offline/Online) from VeSync's device list. The library has no code for these models, so nothing else is available. Heating and cooking appliances are never controlled.

**Leaving a device out:** put its model code (for example `AG500-CS`) in the setting `ignore_models`, comma separated. Those devices get no node, and a node left over from an earlier version is removed at the next start or Discover.

**Never included:** smart scales, pulse oximeters and blood pressure cuffs (personal health data).

**Setup:** type your VeSync email, password and country code into the plugin configuration and restart. Readings refresh about every two minutes. VeSync's cloud reports a changed power state with a delay of a few minutes, so after a command the plugin shows the new Power state at once, checks the real state about fifteen seconds and about a minute later, and keeps the commanded state for two and a half minutes before it trusts the cloud again. If three checks in a row fail, the notice "VeSync: connection lost, restart plugin" appears on the plugin page. If you clear it, it stays cleared while that same problem continues.

**Restart Plugin command:** the VeSync controller node has a Restart Plugin command. Run it from the eisy, UD Mobile or a program and the plugin asks the eisy to restart it about two seconds later. No nodes are removed and nothing is reset; the plugin simply starts again.

## Phone alerts (UD Mobile)

Supports direct UD Mobile alerts, with no program to write: humidifier water low, humidity too high, air cleaner filter life low, poor air quality, and an air cleaner or humidifier going offline. Off until you turn them on.

1. On your phone, install the UD Mobile app, sign in to this eisy and allow notifications.
2. In this plugin's Configuration, add a custom parameter named `phone_alerts` with the value `yes`, and Save.
3. Optional: to alert one UD Mobile group only, add `alert_group` with the group's name exactly as UD Mobile shows it.
4. Optional: add `alert_skip` with the alerts you do not want, separated by commas: water, humidity, filter, air quality, connection. Connection alerts wait: a device must stay offline for 10 minutes before you hear about it, and you get the online again alert only if the lost alert was sent. Change the wait with `alert_delay_minutes` (a number of minutes, 0 = at once).
5. Reload the eisy page, open the VeSync Controller node and press **Send Test Alert**.

## Alexa alerts

Supports Alexa alerts (requires the Alexa Devices plugin): your Echo or speaker group says the same alerts. Off until you turn them on.

1. Install **Alexa Devices**, version 2.2 or newer (2.1 works with Echo numbers only), from the eisy plugin store, and sign it in to Amazon. Page: https://github.com/macjeff/alexa-devices-eisy Forum: https://forum.universal-devices.com/topic/47873-alexa-devices-21-speaks-for-other-plugins/
2. In this plugin's Configuration, add `alexa_alerts` with the value `yes`, and Save.
3. Choose the Echo (optional): see **Pick which Echo speaks** below. Leave `alexa_device` empty and every Echo speaks.
4. Optional: `alexa_message` for your own wording, with {what} where the alert goes. Start it with `[announce]` for a chime.
5. Press **Send Test Alert**. The Echo says it within a few seconds.

- **alexa_device**: which Echo or speaker group speaks. Leave it empty and every Echo speaks. To use one, type its **name** (for example `Kitchen`) or its **number** (for example `5`). Capitals, spaces and apostrophes do not matter: `Jeffs office` finds Jeff's office. Names need Alexa Devices 2.2 or newer. See "Pick which Echo speaks" below for how to find the name and the number.

### Pick which Echo speaks

By default every Echo speaks. To use just one:

1. In eisy-ui, open the **Alexa Devices** plugin and click its **Announcements** node.
2. Press **Set Target**. The list shows every Echo and speaker group with its number, like **Kitchen (5)** or **Jeffs office (11)**. Do not choose one; just read it and close the list.
3. Open this plugin's **Configuration** page, add the setting **alexa_device**, and type the name (`Kitchen`) or the number (`5`). Press **Save**.
4. Press **Send Test Alert** on this plugin's controller node and listen. The Echo you picked should speak.

Good to know:
- A name or a number both work. Names are easier to read; numbers are shorter.
- If two Echos have similar names, type the whole name. A name that fits two Echos is refused, and the log says so.
- If the name matches no Echo, nothing is spoken and the log says "no Echo called ...". Check the spelling against the Set Target list.
- Speaker groups work too, so one group can reach many Echos.
- If you ever delete and reinstall Alexa Devices, names keep working, but numbers might change. Check the Set Target list again.
- To pick the Echo for one message only, start `alexa_message` with `[device Kitchen]` or `[device 5]`. Start it with `[announce]` for the announcement chime. You can use both: `[device Kitchen] [announce] Heads up. {what}`.

`alert_skip` applies to both. Alerts are checked once a minute, starting a few minutes after the plugin starts. They are extra notice only.

## Plugin notices

The messages this plugin shows on its own page about a problem (a failed sign-in, a lost connection and the like) can also alert you. Each is a separate setting, off until you add it: add a custom parameter named `Alert on plugin problem to UD Mobile` with the value `yes`, and/or one named `Alert on plugin problem to Alexa` with the value `yes`, then Save. Optional: `notice_group` sends the UD Mobile ones to another group than `alert_group`. Each problem is sent once, when it first appears. Alexa speaks on the Echo or speaker group set in `alexa_device` (empty or 0 is All Devices) and needs the Alexa Devices plugin.

## Settings (configuration page)

Read first: this uses VeSync's unofficial cloud interface and can stop working at any time. Heating and cooking appliances are read-only.

Enter these values and restart the plugin:

- **username**: the email address of your VeSync account. A second account that your devices are shared to is safest.
- **password**: that account's password.
- **country**: your VeSync account country as a two-letter code, normally `US`.
- **timezone**: your time zone name, for example `America/New_York`.
- **ignore_models** (optional): model codes of devices you do not want as nodes, comma separated, for example `AG500-CS`. Nodes left over from an earlier version are removed at the next start.

On each device node the main status, the one the eisy shows as a dot or on/off state, is **Power**. **Online** is a separate item. The VeSync cloud reports a new power state with a delay, so after a command the node shows the new state at once and then confirms it a little later.

**Humidifier Settings node:** holds the setpoint, mode, Keep Running and Hold choices for the humidifier. See the README.

**Restart Plugin:** the VeSync controller node has a Restart Plugin command that restarts this plugin. Nothing is removed.

