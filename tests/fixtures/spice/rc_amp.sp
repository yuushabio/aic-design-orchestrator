* Resistively loaded common-source stage with a bias subcircuit instance
.subckt bias vbn vdd vss
mp1 vbn vbn vdd vdd pch w=2u l=1u
r1 vbn nb 20k
mn1 nb nb vss vss nch w=1u l=1u
.ends bias

.subckt cs_amp in out vdd vss
Xb vb vdd vss bias
Rb vb in 100k
M1 out in s vss nch w=8u l=0.5u m=2
Rs s vss 500
Rl vdd out 10k
Cc out in 100f
Cl out vss 1p $ load
.ends cs_amp

V1 vdd 0 1.8
Vin in 0 dc 0 ac 1
Xamp in out vdd 0 cs_amp
