.subckt five_transistor_ota_ihp vbias vss vdd von vin vip
mn1 tail vbias vss vss sg13_lv_nmos w=1u l=0.13u ng=2 m=8
mn2 von vin tail vss sg13_lv_nmos w=1u l=0.13u ng=2 m=16
mn3 vop vip tail vss sg13_lv_nmos w=1u l=0.13u ng=2 m=16
mp4 von vop vdd vdd sg13_lv_pmos w=1u l=0.13u ng=2 m=4
mp5 vop vop vdd vdd sg13_lv_pmos w=1u l=0.13u ng=2 m=4
.ends five_transistor_ota_ihp
