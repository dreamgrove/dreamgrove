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

# Match three or more identical symbols alone or on both sides of a title, e.g. --- or === Ironfur ===.
separator = re.compile(r'([^\w\s])\1{2,}(?:\s+.+\s+\1{3,})?')
apl_lists = {}

with open(txt_file, 'r') as apl_file:
    temp_comment = ""
    for line_number, line in enumerate(apl_file, 1):
        if line.startswith('#'):
            temp_comment = line.strip('# \n')
            if separator.fullmatch(temp_comment):
                temp_comment = ""
        if line.startswith('actions'):
            apl = 'default'

            key, value = line.rstrip('\n').split('=', 1)
            pref = key.rstrip('+')
            suf = value.lstrip('/')

            if suf == 'flask' or suf == 'food' or suf == 'augmentation' or suf == 'snapshot_stats':
                continue

            pref_apl_ = pref.split('.')
            if len(pref_apl_) > 1:
                apl = pref_apl_[1]

            actions = apl_lists.setdefault(apl, [])
            # SimC appends with += and separates actions with /. Keep the first line's comment.
            if actions and key.endswith('+') and not value.startswith('/'):
                action, comment = actions[-1]
                actions[-1] = (action + suf, comment)
            elif suf.startswith(('&', '|')):
                raise ValueError(f"{txt_file}:{line_number}: missing action before {suf}")
            else:
                actions.append((suf, temp_comment))
            temp_comment = ""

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
