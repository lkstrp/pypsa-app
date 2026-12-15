from contextgraph import Interactive, Next

node = Interactive(id="home", entry=True, reads=("study_type",), next=(Next("home"),))
