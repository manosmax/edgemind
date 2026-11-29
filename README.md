# EdgeMind

Edge middleware for LLM-assisted smart building monitoring.

Sensors in a building publish readings over MQTT. Small language models on edge devices
(Raspberry Pi, Jetson Nano) turn them into alarm explanations, room summaries, filled-in
missing values and JSON exports. Large building-wide reports go to a cloud worker.
An edge gateway sorts every request into a priority class and admits, queues or rejects it,
so alarms stay fast even when the edge is overloaded.

Course project for CK903 (University of Patras).

Work in progress.
