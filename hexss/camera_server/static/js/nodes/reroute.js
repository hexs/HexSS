window.App = window.App || {};
App.nodes = App.nodes || {};

App.nodes.RerouteComponent = class RerouteComponent extends Rete.Component {
    constructor() {
        super("Reroute");
    }

    builder(node) {
        const kind = node.data.kind || 'trigger';
        node.data.kind = kind;
        const socket = kind === 'camera'
            ? App.cameraSocket
            : kind === 'image'
                ? App.imageSocket
                : App.triggerSocket;

        return node
            .addInput(new Rete.Input('in', "", socket, kind === 'image' || kind === 'trigger'))
            .addOutput(new Rete.Output('out', "", socket, kind !== 'trigger'));
    }

    worker() {}
};
