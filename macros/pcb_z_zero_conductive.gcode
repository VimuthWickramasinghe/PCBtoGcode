; === PCB Conductive Copper Z-Zero Calibration Macro (2-Tap G38.2) ===
; Electrical continuity method: Tool/Bit = GND, PCB Copper = Probe Trigger
; Probes bare copper at current XY and sets PCB top copper surface as G54 Z=0.000
G21 ; Millimeters
G90 ; Absolute positioning
M5 ; Ensure spindle is OFF before conductive probing
S0 ; Ensure spindle RPM is zero
G53 G0 Z10.000 ; Retract spindle to machine top safe Z
(MSG, Position XY over bare copper, clip Bit to GND & Copper to Probe, confirm Spindle OFF)
M0 (Verify XY over bare copper, GND+Probe clips connected, Spindle OFF)
G91 ; Incremental probing moves
G38.2 Z-30.000 F60.0 ; Fast conductive search until bit touches bare copper
G0 Z1.500 ; Back off clear of copper contact
G38.2 Z-4.500 F25.0 ; Slow precision second tap
G90 ; Restore absolute positioning
G10 L20 P1 Z0.000 ; Set exact conductive copper touch surface as G54 Z=0.000
G53 G0 Z10.000 ; Retract safely to machine top Z (remove clips before milling!)
(MSG, Conductive Copper Z=0 complete! Remove alligator clips BEFORE starting spindle)
