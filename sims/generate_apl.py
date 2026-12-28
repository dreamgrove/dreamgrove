import argparse
import os
import re

parser = argparse.ArgumentParser()
parser.add_argument('--spec', choices=['owl', 'cat', 'bear', 'tree'])
parser.add_argument('--ptr', default=False, action='store_true')
parser.add_argument('simcpath', type=str, help='path to SimC root (include \\simc)')
args = parser.parse_args()

spec_map = {
    'owl':  ['owl',  'balance.txt',     'balance_apl.inc',           'balance_ptr.txt',     'balance_apl_ptr.inc'           ],
    'cat':  ['cat',  'feral.txt',       'feral_apl.inc',             'feral_ptr.txt',       'feral_apl_ptr.inc'             ],
    'bear': ['bear', 'guardian.simc',   'guardian_apl.inc',          'guardian_ptr.simc',    'guardian_apl_ptr.inc'          ],
    'tree': ['tree', 'restoration.txt', 'restoration_druid_apl.inc', 'restoration_ptr.txt', 'restoration_druid_apl_ptr.inc' ],
}

spec_data = spec_map.get(args.spec)
if args.ptr:
    txt_file = os.path.join(spec_data[0], spec_data[3])
    inc_file = spec_data[4]
else:
    txt_file = os.path.join(spec_data[0], spec_data[1])
    inc_file = spec_data[2]

# A divider is a repeated symbol, optionally framing a title.
separator = re.compile(
    r'([^\w\s])\1{2,}'        # --- or ===
    r'(?:\s+.+\s+\1{3,})?'   # optional title and matching closing symbols
)
implicit_actions = {'flask', 'food', 'augmentation', 'snapshot_stats'}
source_lists = {}

with open(txt_file, 'r') as apl_file:
    pending_comment = None
    for line_number, line in enumerate(apl_file, 1):
        if line.startswith('#'):
            comment = line.strip('# \n')
            pending_comment = "" if separator.fullmatch(comment) else comment
        if not line.startswith('actions'):
            continue

        key, _, value = line.rstrip('\n').partition('=')
        _, _, name = key.removesuffix('+').partition('.')
        actions = source_lists.setdefault(name or 'default', [])
        fragment = value.removeprefix('/')
        if not fragment.strip():
            raise ValueError(f"{txt_file}:{line_number}: empty action")

        # Only += without a slash can extend the last action in this list.
        if actions and key.endswith('+') and not value.startswith('/'):
            previous, comment = actions[-1]
            if previous in implicit_actions and fragment.startswith(('&', '|')):
                raise ValueError(f"{txt_file}:{line_number}: missing condition before {fragment}")
            actions[-1] = (previous + fragment, comment)
        elif fragment.startswith(('&', '|')):
            raise ValueError(f"{txt_file}:{line_number}: missing action before {fragment}")
        else:
            actions.append((fragment, pending_comment))
        pending_comment = None

# SimC supplies these actions. Carry their comments to the next emitted action.
apl_lists = {}
for name, actions in source_lists.items():
    comment = ""
    for action, note in actions:
        if note is not None:
            comment = note
        if action in implicit_actions:
            continue
        apl_lists.setdefault(name, []).append((action, comment))
        comment = ""

with open(os.path.join(args.simcpath, 'engine', 'class_modules', 'apl', 'druid', inc_file), 'w') as inc:
    for apl in apl_lists.keys():
        apl_var = apl
        if apl_var == 'default':
            apl_var = 'def'

        inc.write('action_priority_list_t* ' + apl_var + ' = p->get_action_priority_list( \"' + apl + '\" );\n')

    for apl in apl_lists.keys():
        apl_var = apl
        if apl_var == 'default':
            apl_var = 'def'

        inc.write('\n')
        for action in apl_lists[apl]:
            if action[1]:
                inc.write(apl_var + '->add_action( \"' + action[0] + '\",\"'+action[1]+'\" );\n')
            else:
                inc.write(apl_var + '->add_action( \"' + action[0] + '\" );\n')
