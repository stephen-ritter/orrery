# COSMOS loads this class when it parses the target in Ruby. The check runs in the
# flight target's Python interface (orrery_prerequisite.py); here it accepts.
require 'openc3/packets/command_validator'

class OrreryPrerequisite < OpenC3::CommandValidator
  def initialize(command = nil, *args)
    super(command)
    @args = args
  end

  def pre_check(_command)
    [true, nil]
  end

  def post_check(_command)
    [true, nil]
  end
end
