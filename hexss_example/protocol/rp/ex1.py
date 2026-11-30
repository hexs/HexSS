from hexss.protocol.raspberrypi import IOController, off, server, EventType

if __name__ == "__main__":
    io = IOController()

    io.add_input("Limit Switch", 23, pull_up=True, bounce_time=0.02)
    io.add_output("LED R", 14, active_high=False, initial_value=False)
    io.add_output("LED G", 15, active_high=False, initial_value=False)

    io.exclusive("LED R", "LED G")
    io.interlock("LED R", [off("LED G"), ], hold=0.1, timeout=10.0, )
    io.interlock("LED G", [off("LED R"), ], hold=0.1, timeout=10.0, )

    # def change(ev):
    #     print(ev)
    #     if ev.name == 'Limit Switch':
    #         if ev.event_type == EventType.ON:
    #             io.get('LED G').on()
    #         else:
    #             io.get('LED G').off()
    #
    #
    # io.on_change(change)
    try:
        server.run(io, host='0.0.0.0', port=2003)
    finally:
        io.close()
