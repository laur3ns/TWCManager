# TWC protocol notes

These notes describe the RS-485 protocol that Tesla Wall Connectors (v2) use for load sharing. Chris Dragon and users of the Tesla Motors Club forum reverse engineered the protocol. The notes were comments in `TWCManager.py`. They are kept here unchanged, so the code is easier to read.

Some notes describe features that this fork has removed (Tesla car API, green energy tracking, fake slave mode). They are kept for reference.

## Purpose of TWCManager

Original description by Chris Dragon.

```text
What's TWCManager good for?

This script (TWCManager) pretends to be a Tesla Wall Charger (TWC) set to
master mode. When wired to the IN or OUT pins of real TWC units set to slave
mode (rotary switch position F), TWCManager can tell them to limit car
charging to any whole amp value between 5A and the max rating of the charger.
Charging can also be stopped so the car goes to sleep.

This level of control is useful for having TWCManager track the real-time
availability of green energy sources and direct the slave TWCs to use near the
exact amount of energy available. This saves energy compared to sending the
green energy off to a battery for later car charging or off to the grid where
some of it is lost in transmission.

TWCManager can also be set up to only allow charging during certain hours,
stop charging if a grid overload or "save power day" is detected, reduce
charging on one TWC when a "more important" one is plugged in, or whatever
else you might want to do.

One thing TWCManager does not have direct access to is the battery charge
percentage of each plugged-in car. There are hints on forums that some TWCs
do report battery state, but we have yet to see a TWC send such a message.
It's possible the feature exists in TWCs with newer firmware.
This is unfortunate, but if you own a Tesla vehicle being charged, people have
figured out how to get its charge state by contacting Tesla's servers using
the same password you use in the Tesla phone app. Be very careful not to
expose that password because it allows unlocking and starting the car.
```

## Load sharing protocol overview

How slave and master TWCs link and exchange heartbeats.

```text
Overview of protocol TWCs use to load share

A TWC set to slave mode (rotary switch position F) sends a linkready message
every 10 seconds.
The message contains a unique 4-byte id that identifies that particular slave
as the sender of the message.

A TWC set to master mode sees a linkready message. In response, it sends a
heartbeat message containing the slave's 4-byte id as the intended recipient
of the message.
The master's 4-byte id is included as the sender of the message.

Slave sees a heartbeat message from master directed to its unique 4-byte id
and responds with its own heartbeat message containing the master's 4-byte id
as the intended recipient of the message.
The slave's 4-byte id is included as the sender of the message.

Master sends a heartbeat to a slave around once per second and expects a
response heartbeat from the slave.
Slaves do not send heartbeats without seeing one from a master first. If
heartbeats stop coming from master, slave resumes sending linkready every 10
seconds.
If slaves stop replying to heartbeats from master, master stops sending
heartbeats after about 26 seconds.

Heartbeat messages contain a data block used to negotiate the amount of power
available to each slave and to the master.
The first byte is a status indicating things like is TWC plugged in, does it
want power, is there an error, etc.
Next two bytes indicate the amount of power requested or the amount allowed in
0.01 amp increments.
Next two bytes indicate the amount of power being used to charge the car, also in
0.01 amp increments.
Remaining bytes always contain a value of 0.
```

## Message framing

How messages start and end on the RS-485 bus, and what happens without termination resistors.

```text
Messages are usually 17 bytes or longer and end with \xc0\xfe.
However, when the network lacks termination and bias
resistors, the last byte (\xfe) may be corrupted or even
missing, and you may receive additional garbage bytes between
messages.

TWCs seem to account for corruption at the end and between
messages by simply ignoring anything after the final \xc0 in a
message, so we use the same tactic. If c0 happens to be within
the corrupt noise between messages, we ignore it by starting a
new message whenever we see a c0 before 15 or more bytes are
received.

Uncorrupted messages can be over 17 bytes long when special
values are "escaped" as two bytes. See notes in send_msg.

To prevent most noise between messages, add a 120ohm
"termination" resistor in parallel to the D+ and D- lines.
Also add a 680ohm "bias" resistor between the D+ line and +5V
and a second 680ohm "bias" resistor between the D- line and
ground. See here for more information:
  https://www.ni.com/support/serial/resinfo.htm
  http://www.ti.com/lit/an/slyt514/slyt514.pdf
This explains what happens without "termination" resistors:
  https://e2e.ti.com/blogs_/b/analogwire/archive/2016/07/28/rs-485-basics-when-termination-is-necessary-and-how-to-do-it-properly
```

## Master linkready1

Sent by a master after power-on or reset.

```text
When master is powered on or reset, it sends 5 to 7 copies of this
linkready1 message followed by 5 copies of linkready2 (I've never seen
more or less than 5 of linkready2).

This linkready1 message advertises master's TWCID to other slaves on the
network.
If a slave happens to have the same id as master, it will pick a new
random TWCID. Other than that, slaves don't seem to respond to linkready1.

linkready1 and linkready2 are identical except FC E1 is replaced by FB E2
in bytes 2-3. Both messages will cause a slave to pick a new id if the
slave's id conflicts with master.
If a slave stops sending heartbeats for awhile, master may send a series
of linkready1 and linkready2 messages in seemingly random order, which
means they don't indicate any sort of startup state.

linkready1 is not sent again after boot/reset unless a slave sends its
linkready message.
At that point, linkready1 message may start sending every 1-5 seconds, or
it may not be sent at all.
Behaviors I've seen:
  Not sent at all as long as slave keeps responding to heartbeat messages
  right from the start.
  If slave stops responding, then re-appears, linkready1 gets sent
  frequently.

One other possible purpose of linkready1 and/or linkready2 is to trigger
an error condition if two TWCs on the network transmit those messages.
That means two TWCs have rotary switches setting them to master mode and
they will both flash their red LED 4 times with top green light on if that
happens.

Also note that linkready1 starts with FC E1 which is similar to the FC D1
message that masters send out every 4 hours when idle. Oddly, the FC D1
message contains all zeros instead of the master's id, so it seems
pointless.

I also don't understand the purpose of having both linkready1 and
linkready2 since only two or more linkready2 will provoke a response from
a slave regardless of whether linkready1 was sent previously. Firmware
trace shows that slaves do something somewhat complex when they receive
linkready1 but I haven't been curious enough to try to understand what
they're doing. Tests show neither linkready1 or 2 are necessary. Slaves
send slave linkready every 10 seconds whether or not they got master
linkready1/2 and if a master sees slave linkready, it will start sending
the slave master heartbeat once per second and the two are then connected.
```

## Master linkready2

Sent by a master after linkready1. Two copies make a slave reply.

```text
This linkready2 message is also sent 5 times when master is booted/reset
and then not sent again if no other TWCs are heard from on the network.
If the master has ever seen a slave on the network, linkready2 is sent at
long intervals.
Slaves always ignore the first linkready2, but respond to the second
linkready2 around 0.2s later by sending five slave linkready messages.

It may be that this linkready2 message that sends FB E2 and the master
heartbeat that sends fb e0 message are really the same, (same FB byte
which I think is message type) except the E0 version includes the TWC ID
of the slave the message is intended for whereas the E2 version has no
recipient TWC ID.

Once a master starts sending heartbeat messages to a slave, it
no longer sends the global linkready2 message (or if it does,
they're quite rare so I haven't seen them).
```

## Master heartbeat data

The data block that the master sends to a slave in each heartbeat (command byte, offered current).

```text
Heartbeat includes 7 bytes (Protocol 1) or 9 bytes (Protocol 2) of data
that we store in masterHeartbeatData.

Meaning of data:

Byte 1 is a command:
  00 Make no changes
  02 Error
    Byte 2 appears to act as a bitmap where each set bit causes the
    slave TWC to enter a different error state. First 8 digits below
    show which bits are set and these values were tested on a Protocol
    2 TWC:
      0000 0001 = Middle LED blinks 3 times red, top LED solid green.
                  Manual says this code means 'Incorrect rotary switch
                  setting.'
      0000 0010 = Middle LED blinks 5 times red, top LED solid green.
                  Manual says this code means 'More than three Wall
                  Connectors are set to Slave.'
      0000 0100 = Middle LED blinks 6 times red, top LED solid green.
                  Manual says this code means 'The networked Wall
                  Connectors have different maximum current
                  capabilities.'
  	0000 1000 = No effect
  	0001 0000 = No effect
  	0010 0000 = No effect
  	0100 0000 = No effect
      1000 0000 = No effect
    When two bits are set, the lowest bit (rightmost bit) seems to
    take precedence (ie 111 results in 3 blinks, 110 results in 5
    blinks).

    If you send 02 to a slave TWC with an error code that triggers
    the middle LED to blink red, slave responds with 02 in its
    heartbeat, then stops sending heartbeat and refuses further
    communication. Slave's error state can be cleared by holding red
    reset button on its left side for about 4 seconds.
    If you send an error code with bitmap 11110xxx (where x is any bit),
    the error can not be cleared with a 4-second reset.  Instead, you
    must power cycle the TWC or 'reboot' reset which means holding
    reset for about 6 seconds till all the LEDs turn green.
  05 Tell slave charger to limit power to number of amps in bytes 2-3.

Protocol 2 adds a few more command codes:
  06 Increase charge current by 2 amps.  Slave changes its heartbeat
     state to 06 in response. After 44 seconds, slave state changes to
     0A but amp value doesn't change.  This state seems to be used to
     safely creep up the amp value of a slave when the Master has extra
     power to distribute.  If a slave is attached to a car that doesn't
     want that many amps, Master will see the car isn't accepting the
     amps and stop offering more.  It's possible the 0A state change
     is not time based but rather indicates something like the car is
     now using as many amps as it's going to use.
  07 Lower charge current by 2 amps. Slave changes its heartbeat state
     to 07 in response. After 10 seconds, slave raises its amp setting
     back up by 2A and changes state to 0A.
     I could be wrong, but when a real car doesn't want the higher amp
     value, I think the TWC doesn't raise by 2A after 10 seconds. Real
     Master TWCs seem to send 07 state to all children periodically as
     if to check if they're willing to accept lower amp values. If
     they do, Master assigns those amps to a different slave using the
     06 state.
  08 Master acknowledges that slave stopped charging (I think), but
     the next two bytes contain an amp value the slave could be using.
  09 Tell slave charger to limit power to number of amps in bytes 2-3.
     This command replaces the 05 command in Protocol 1. However, 05
     continues to be used, but only to set an amp value to be used
     before a car starts charging. If 05 is sent after a car is
     already charging, it is ignored.

Byte 2-3 is the max current a slave TWC can charge at in command codes
05, 08, and 09. In command code 02, byte 2 is a bitmap. With other
command codes, bytes 2-3 are ignored.
If bytes 2-3 are an amp value of 0F A0, combine them as 0x0fa0 hex
which is 4000 in base 10. Move the decimal point two places left and
you get 40.00Amps max.

Byte 4: 01 when a Master TWC is physically plugged in to a car.
Otherwise 00.

Remaining bytes are always 00.

Example 7-byte data that real masters have sent in Protocol 1:
  00 00 00 00 00 00 00  (Idle)
  02 04 00 00 00 00 00  (Error bitmap 04.  This happened when I
                        advertised a fake Master using an invalid max
                        amp value)
  05 0f a0 00 00 00 00  (Master telling slave to limit power to 0f a0
                        (40.00A))
  05 07 d0 01 00 00 00  (Master plugged in to a car and presumably
                         telling slaves to limit power to 07 d0
                         (20.00A). 01 byte indicates Master is plugged
                         in to a car.)
```

## Slave heartbeat data

The data block that a slave sends back (state codes, current limit, actual current). From the removed fake slave code.

```text
Send slave heartbeat

Heartbeat includes data we store in slaveHeartbeatData.
Meaning of data:

Byte 1 is a state code:
  00 Ready
     Car may or may not be plugged in.
     When car has reached its charge target, I've repeatedly seen it
     change from 03 to 00 the moment I wake the car using the phone app.
  01 Plugged in, charging
  02 Error
     This indicates an error such as not getting a heartbeat message
     from Master for too long.
  03 Plugged in, do not charge
     I've seen this state briefly when plug is first inserted, and
     I've seen this state remain indefinitely after pressing stop
     charge on car's screen or when the car reaches its target charge
     percentage. Unfortunately, this state does not reliably remain
     set, so I don't think it can be used to tell when a car is done
     charging. It may also remain indefinitely if TWCManager script is
     stopped for too long while car is charging even after TWCManager
     is restarted. In that case, car will not charge even when start
     charge on screen is pressed - only re-plugging in charge cable
     fixes it.
  04 Plugged in, ready to charge or charge scheduled
     I've seen this state even when car is set to charge at a future
     time via its UI. In that case, it won't accept power offered to
     it.
  05 Busy?
     I've only seen it hit this state for 1 second at a time and it
     can seemingly happen during any other state. Maybe it means wait,
     I'm busy? Communicating with car?
  08 Starting to charge?
     This state may remain for a few seconds while car ramps up from
     0A to 1.3A, then state usually changes to 01. Sometimes car skips
     08 and goes directly to 01.
     I saw 08 consistently each time I stopped fake master script with
     car scheduled to charge, plugged in, charge port blue. If the car
     is actually charging and you stop TWCManager, after 20-30 seconds
     the charge port turns solid red, steering wheel display says
     "charge cable fault", and main screen says "check charger power".
     When TWCManager is started, it sees this 08 status again. If we
     start TWCManager and send the slave a new max power value, 08
     becomes 00 and car starts charging again.

  Protocol 2 adds a number of other states:
  06, 07, 09
     These are each sent as a response to Master sending the
     corresponding state. Ie if Master sends 06, slave responds with
     06. See notes in send_master_heartbeat for meaning.
  0A Amp adjustment period complete
     Master uses state 06 and 07 to raise or lower the slave by 2A
     temporarily.  When that temporary period is over, it changes
     state to 0A.
  0F was reported by another user but I've not seen it during testing
     and have no idea what it means.

Byte 2-3 is the max current available as provided by bytes 2-3 in our
fake master status.
For example, if bytes 2-3 are 0F A0, combine them as 0x0fa0 hex which
is 4000 in base 10. Move the decimal point two places left and you get
40.00Amps max.

Byte 4-5 represents the power the car is actually drawing for
charging. When a car is told to charge at 19A you may see a value like
07 28 which is 0x728 hex or 1832 in base 10. Move the decimal point
two places left and you see the charger is using 18.32A.
Some TWCs report 0A when a car is not charging while others may report
small values such as 0.25A. I suspect 0A is what should be reported
and any small value indicates a minor calibration error.

Remaining bytes are always 00 00 from what I've seen and could be
reserved for future use or may be used in a situation I've not
observed.  Protocol 1 uses two zero bytes while protocol 2 uses four.

##############################
How was the above determined?

An unplugged slave sends a status like this:
  00 00 00 00 19 00 00

A real master always sends all 00 status data to a slave reporting the
above status. slaveHeartbeatData[0] is the main driver of how master
responds, but whether slaveHeartbeatData[1] and [2] have 00 or non-00
values also matters.

I did a test with a protocol 1 TWC with fake slave sending
slaveHeartbeatData[0] values from 00 to ff along with
slaveHeartbeatData[1-2] of 00 and whatever
value Master last responded with. I found:
  Slave sends:     04 00 00 00 19 00 00
  Master responds: 05 12 c0 00 00 00 00

  Slave sends:     04 12 c0 00 19 00 00
  Master responds: 00 00 00 00 00 00 00

  Slave sends:     08 00 00 00 19 00 00
  Master responds: 08 12 c0 00 00 00 00

  Slave sends:     08 12 c0 00 19 00 00
  Master responds: 00 00 00 00 00 00 00

In other words, master always sends all 00 unless slave sends
slaveHeartbeatData[0] 04 or 08 with slaveHeartbeatData[1-2] both 00.

I interpret all this to mean that when slave sends
slaveHeartbeatData[1-2] both 00, it's requesting a max power from
master. Master responds by telling the slave how much power it can
use. Once the slave is saying how much max power it's going to use
(slaveHeartbeatData[1-2] = 12 c0 = 32.00A), master indicates that's
fine by sending 00 00.

However, if the master wants to set a lower limit on the slave, all it
has to do is send any heartbeatData[1-2] value greater than 00 00 at
any time and slave will respond by setting its
slaveHeartbeatData[1-2] to the same value.

I thought slave might be able to negotiate a lower value if, say, the
car reported 40A was its max capability or if the slave itself could
only handle 80A, but the slave dutifully responds with the same value
master sends it even if that value is an insane 655.35A. I tested
these values on car which has a 40A limit when AC charging and
slave accepts them all:
  0f aa (40.10A)
  1f 40 (80.00A)
  1f 41 (80.01A)
  ff ff (655.35A)
```

## kWh and voltage message

Reply to the FB EB query on newer TWC firmware.

```text
Handle kWh total and voltage message from slave.

This message can only be generated by TWCs running newer
firmware.  I believe it's only sent as a response to a
message from Master in this format:
  FB EB <Master TWCID> <Slave TWCID> 00 00 00 00 00 00 00 00 00
Since we never send such a message, I don't expect a slave
to ever send this message to us, but we handle it just in
case.
According to FuzzyLogic, this message has the following
format on an EU (3-phase) TWC:
  FD EB <Slave TWCID> 00000038 00E6 00F1 00E8 00
  00000038 (56) is the total kWh delivered to cars
    by this TWC since its construction.
  00E6 (230) is voltage on phase A
  00F1 (241) is voltage on phase B
  00E8 (232) is voltage on phase C

I'm guessing in world regions with two-phase power that
this message would be four bytes shorter, but the pattern
above will match a message of any length that starts with
FD EB.
```

## Charging efficiency at low current

Background for the minAmpsPerTWC setting.

```text
https://teslamotorsclub.com/tmc/threads/model-s-gen2-charger-efficiency-testing.78740/#post-1844789
says you're using 10.85% more power (91.75/82.77=1.1085) charging at 5A vs 40A,
2.48% more power at 10A vs 40A, and 1.9% more power at 20A vs 40A.  This is
using a car with 2nd generation onboard AC/DC converter (VINs ending in 20000
and higher).
https://teslamotorsclub.com/tmc/threads/higher-amp-charging-is-more-efficient.24972/
says that cars using a 1st generation charger may use up to 30% more power
at 6A vs 40A!  However, the data refers to 120V 12A charging vs 240V 40A
charging. 120V 12A is technically the same power as 240V 6A, but the car
batteries need 400V DC to charge and a lot more power is wasted converting
120V AC to 400V DC than 240V AC to 400V DC.

The main point is 6A charging wastes a lot of power, so we default to charging
at a minimum of 12A by setting minAmpsPerTWC to 12. I picked 12A instead of 10A
because there is a theory that multiples of 3A are most efficient, though I
couldn't find any data showing that had been tested.

Most EU chargers are connected to 230V, single-phase power which means 12A is
about the same power as in US chargers. If you have three-phase power, you can
lower minAmpsPerTWC to 6 and still be charging with more power than 12A on
single-phase.  For example, 12A * 230V * 1 = 2760W for single-phase power, while
6A * 230V * 3 = 4140W for three-phase power. Consult an electrician if this
doesn't make sense.

https://forums.tesla.com/forum/forums/charging-lowest-amperage-purposely
says another reason to charge at higher power is to preserve battery life.
The best charge rate is the capacity of the battery pack / 2.  Home chargers
can't reach that rate, so charging as fast as your wiring supports is best
from that standpoint.  It's not clear how much damage charging at slower
rates really does.
```

## Web interface IPC queue

How the web pages talk to TWCManager through a SysV message queue.

```text
Create an IPC (Interprocess Communication) message queue that we can
periodically check to respond to queries from the TWCManager web interface.

These messages will contain commands like "start charging at 10A" or may ask
for information like "how many amps is the solar array putting out".

The message queue is identified by a numeric key. This script and the web
interface must both use the same key. The "ftok" function facilitates creating
such a key based on a shared piece of information that is not likely to
conflict with keys chosen by any other process in the system.

ftok reads the inode number of the file or directory pointed to by its first
parameter. This file or dir must already exist and the permissions on it don't
seem to matter. The inode of a particular file or dir is fairly unique but
doesn't change often so it makes a decent choice for a key.  We use the parent
directory of the TWCManager script.

The second parameter to ftok is a single byte that adds some additional
uniqueness and lets you create multiple queues linked to the file or dir in
the first param. We use 'T' for Tesla.

If you can't get this to work, you can also set key = <some arbitrary number>
and in the web interface, use the same arbitrary number. While that could
conflict with another process, it's very unlikely to.
```

The queue can disappear while TWCManager runs: systemd-logind removes all
SysV IPC objects of user `pi` when the last login session of `pi` ends
(`RemoveIPC=yes`). TWCManager then opens a new queue with the same key
(`web_ipc_receive`), and `twc-logind.conf` sets `RemoveIPC=no`. An error in
the web interface handling is logged and never stops the RS-485 loop.

## Inspecting IPC queues

Useful commands on the Pi.

```text
After the IPC message queue is created, if you type 'sudo ipcs -q' on the
command like, you should see something like:
------ Message Queues --------
key        msqid      owner      perms      used-bytes   messages
0x5402ed16 491520     pi         666        0            0

Notice that we've created the only IPC message queue in the system. Apparently
default software on the pi doesn't use IPC or if it does, it creates and
deletes its message queues quickly.

If you want to get rid of all queues because you created extras accidentally,
reboot or type 'sudo ipcrm -a msg'.  Don't get rid of all queues if you see
ones you didn't create or you may crash another process.
Find more details in IPC here:
http://www.onlamp.com/pub/a/php/2004/05/13/shared_memory.html
```
