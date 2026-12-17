from typed import models as m


def run(out):
    out("attr", m.ByAttr().go_attr())
    out("star", m.ByStar().go_star())
    out("alias", m.ByAlias().go_alias())
    out("call", m.ByCall().go_call())
    out("tc", m.ByTC().go_tc())
    out("tuple", m.ByTuple().go_tuple())
    out("type", m.ByType().go_type())
    out("func", m.ByFunc().go_func())
    out("plain", m.ByAttr().go_plain())
    out("p_attr", m.via_param_attr(m.ByAttr()))
    out("p_tc", m.via_param_tc(m.ByTC()))
    out("p_call", m.via_param_call(m.ByCall()))
    out("p_tuple", m.via_param_tuple(m.ByTuple()))
    out("p_type", m.via_param_type(m.ByType()))
    out("p_func", m.via_param_func(m.ByFunc()))
    out("p_plain", m.via_param_plain(m.ByAttr()))
    out("unrelated", m.MadeUnrelated().run_tick())
